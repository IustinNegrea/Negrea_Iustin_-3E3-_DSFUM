"""Test client pentru protocolul SD Manager (fara GUI).

Ruleaza: py L10/python/test_protocol.py
"""
import sys
import time

import serial

PORT = "COM7"
BAUD = 115200
CHUNK = 32  # identic cu buf[] din readExact() de pe Arduino


class Terminal:
    def __init__(self, port=PORT, baud=BAUD):
        self.ser = serial.Serial(port, baud, timeout=2)
        # placa se reseteaza la deschiderea portului; asteptam CARD|
        for _ in range(30):
            line = self.line()
            if line.startswith("CARD|"):
                break

    # --- citire
    def line(self):
        raw = self.ser.readline()
        return raw.decode("ascii", errors="replace").strip() if raw else ""

    def one(self, text):
        """Comanda cu raspuns pe o singura linie."""
        self.ser.write((text + "\n").encode("ascii"))
        return self.line()

    def until_end(self, text):
        """Comanda cu raspuns pe mai multe linii pana la END| sau ERR:."""
        self.ser.write((text + "\n").encode("ascii"))
        lines = []
        while True:
            line = self.line()
            if not line:
                break
            lines.append(line)
            if line.startswith("END|") or line.startswith("ERR:"):
                break
        return lines

    def write(self, name, data, append=False):
        cmd = "APPEND" if append else "WRITE"
        self.ser.write((f"{cmd}|{name}|{len(data)}\n").encode("ascii"))
        first = self.line()
        if not first.startswith("READY"):
            return [first]
        for i in range(0, len(data), CHUNK):
            self.ser.write(data[i:i + CHUNK])
            ack = self.ser.read(1)
            if ack != b".":
                return ["ERR:ACK", ack.decode("ascii", errors="replace")]
        return [self.line()]

    def read(self, name):
        self.ser.write((f"READ|{name}\n").encode("ascii"))
        data = bytearray()
        lines = []
        while True:
            line = self.line()
            if not line:
                break
            lines.append(line)
            if line.startswith("D|"):
                data += bytes.fromhex(line[2:])
            elif line.startswith("END|") or line.startswith("ERR:"):
                break
        return bytes(data), lines

    def close(self):
        self.ser.close()


def check(label, actual, expected):
    ok = expected in actual
    print(f"{label:<24} -> {actual}")
    if not ok:
        print(f"   ATENTIE: asteptam {expected!r}")
    return ok


def main():
    try:
        term = Terminal()
    except serial.SerialException as e:
        print(f"Nu pot deschide {PORT}: {e}")
        return 1

    test_dir = "T10TMP"
    test_file = "HELLO.TXT"
    payload = b"Salut din L10! 0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ"

    print("=== 1. Handshake, cale curenta, lista ===")
    check("PING", term.one("PING"), "PONG")
    check("PWD", term.one("PWD"), "PWD|")
    check("LS", term.until_end("LS"), "END|")

    print("\n=== 2. Folder nou (idempotent) ===")
    check("MKDIR|" + test_dir, term.one("MKDIR|" + test_dir), "OK|MKDIR")
    check("MKDIR|" + test_dir, term.one("MKDIR|" + test_dir), "EXIST")

    print("\n=== 3. Intrare in folder ===")
    check("CD|" + test_dir, term.one("CD|" + test_dir), "PWD|/" + test_dir)

    print("\n=== 4. Scriere fisier (blocuri de 32 B + ACK '.') ===")
    check("WRITE", term.write(test_file, payload), f"OK|WRITE|{len(payload)}")

    print("\n=== 5. Citire si verificare continut ===")
    data, lines = term.read(test_file)
    print("READ ->", lines[-1] if lines else None)
    print("   continut identic:", data == payload)

    print("\n=== 6. Adaugare la fisier (APPEND) ===")
    check("APPEND", term.write(test_file, b"XYZ", append=True), "OK|APPEND|3")
    data, lines = term.read(test_file)
    print("   lungime dupa APPEND:", len(data), "->", data == payload + b"XYZ")

    print("\n=== 7. Cautare si selectie pe TFT ===")
    check("FIND|HELLO", term.until_end("FIND|HELLO"), "H|")
    check("SEL", term.one("SEL|" + test_file), "OK|SEL")
    check("SCROLL|1", term.one("SCROLL|1"), "OK|SCROLL")
    check("SCROLL|-1", term.one("SCROLL|-1"), "OK|SCROLL")

    print("\n=== 8. Erori de protocol ===")
    check("READ|NOPE.TXT", term.until_end("READ|NOPE.TXT"), "NOENT")
    check("RM|" + test_dir, term.one("RM|" + test_dir), "ISDIR")
    check("BOGUS", term.one("BOGUS"), "CMD")
    check("WRITE fara lungime", term.one("WRITE|" + test_file), "ARGS")

    print("\n=== 9. Curatenie: fisier, folder ===")
    check("RM|" + test_file, term.one("RM|" + test_file), "OK|RM")
    check("CD|..", term.one("CD|.."), "PWD|/")
    check("RMDIR|" + test_dir, term.one("RMDIR|" + test_dir), "OK|RMDIR")
    check("RMDIR|" + test_dir, term.one("RMDIR|" + test_dir), "NOENT")

    print("\n=== 10. Folder ne-gol nu se sterge ===")
    term.one("MKDIR|KEEP")
    check("CD|KEEP", term.one("CD|KEEP"), "PWD|/KEEP")
    term.write("A.TXT", b"x")
    check("CD|..", term.one("CD|.."), "PWD|/")
    check("RMDIR|KEEP", term.one("RMDIR|KEEP"), "NOTEMPTY")
    check("CD|KEEP", term.one("CD|KEEP"), "PWD|/KEEP")
    check("RM|A.TXT", term.one("RM|A.TXT"), "OK|RM")
    check("CD|..", term.one("CD|.."), "PWD|/")
    check("RMDIR|KEEP", term.one("RMDIR|KEEP"), "OK|RMDIR")

    print("\n=== 11. Rezistenta: 20 x LS ===")
    for _ in range(20):
        term.until_end("LS")
    check("PWD", term.one("PWD"), "PWD|")
    check("LS", term.until_end("LS"), "END|")

    term.close()
    print("\nTest terminat. Verifica si ecranul TFT (cale, lista, detalii).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
