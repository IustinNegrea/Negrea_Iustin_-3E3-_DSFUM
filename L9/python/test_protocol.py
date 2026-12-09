"""Test client pentru protocolul Casei de marcat (fara GUI).

Ruleaza: py L9/python/test_protocol.py
"""
import sys
import time

import serial

PORT = "COM6"
BAUD = 115200


class Terminal:
    def __init__(self, port=PORT, baud=BAUD):
        self.ser = serial.Serial(port, baud, timeout=1)
        time.sleep(2.0)              # asteapta bootloaderul dupa deschiderea portului
        self.ser.reset_input_buffer()

    def read_lines(self, wait=0.35):
        time.sleep(wait)
        lines = []
        while self.ser.in_waiting:
            line = self.ser.readline().decode("utf-8", errors="replace").strip()
            if line:
                lines.append(line)
        return lines

    def cmd(self, text, wait=0.30):
        self.ser.reset_input_buffer()
        self.ser.write((text + "\n").encode("utf-8"))
        return self.read_lines(wait)

    def close(self):
        self.ser.close()


def show(term, command, expected=None):
    raspuns = term.cmd(command)
    print(f"{command:<16} -> {raspuns}")
    if expected is not None and not any(expected in line for line in raspuns):
        print(f"   ATENTIE: asteptam {expected!r}")
    return raspuns


def main():
    try:
        term = Terminal()
    except serial.SerialException as e:
        print(f"Nu pot deschide {PORT}: {e}")
        return 1

    print("=== 1. Handshake si lista magazinului curent ===")
    show(term, "PING", "PONG")
    show(term, "LIST?", "END")

    print("\n=== 2. Lapte 1,50 L (pas 10 cL) ===")
    show(term, "SEL:1", "OK|SEL")
    show(term, "QTY:150", "OK|QTY")
    show(term, "STATE?", "|150|1|")
    show(term, "ADD", "OK|ADD")

    print("\n=== 3. Oua 10 buc (pas 1) ===")
    show(term, "SEL:2")
    show(term, "QTY:10", "OK|QTY")
    show(term, "ADD", "OK|ADD")
    show(term, "STATE?", "|2|1425|")

    print("\n=== 4. Carne pui: 1,270 kg -> aliniat la pasul de 50 g => 1,250 kg ===")
    show(term, "SEL:3")
    show(term, "QTY:1270", "OK|QTY")
    state = show(term, "STATE?", "|1250|1|")
    show(term, "ADD")

    print("\n=== 5. Total: 825 + 600 + 3613 = 5038 centi = 50.38 RON ===")
    final = show(term, "STATE?", "|3|5038|")
    show(term, "CLOSE", "CLOSED|5038")

    print("\n=== 6. Regula anti-fantoma: farmacia nu are Tigari ===")
    show(term, "STORE:2", "OK|STORE")
    show(term, "LIST?", "END")
    show(term, "SEL:8", "ERR:PHANTOM")

    print("\n=== 7. Calibrare butoane (valoarea A0, apasa pe rand) ===")
    print("   RAW acum:", term.cmd("RAW?"))

    show(term, "STORE:1", "OK|STORE")

    print("\n=== 8. 100 kg pui: fara overflow uint16 ===")
    show(term, "SEL:3", "OK|SEL")
    show(term, "QTY:100000", "OK|QTY")
    show(term, "STATE?", "|100000|1|0|0|289000")  # 100000 g = 100.000 kg, linie = 2890.00
    show(term, "ADD", "OK|ADD")
    show(term, "CLOSE", "CLOSED|289000")          # 100 kg x 28.90 = 2890.00 RON
    show(term, "STATE?", "|289000")               # campul 9 = ultimul bon (notificare GUI)

    print("\n=== 9. Catalog editabil in EEPROM + cautare ===")
    show(term, "CATALOG?", "CAT|1|1|Lapte|L|550|10|2")
    show(term, "ITEMADD:1|Cafea|L|999|20", "OK|ITEMADD")
    show(term, "FIND:cafea", "CAT|9|1|Cafea|L|999|20|2")
    show(term, "ITEMEDIT:9|1|Cafea|L|777|20", "OK|ITEMEDIT")
    show(term, "FIND:cafea", "CAT|9|1|Cafea|L|777|20|2")   # cautarea e dupa nume
    show(term, "ITEMDEL:9", "OK|ITEMDEL")
    show(term, "FIND:cafea", "END")
    show(term, "CATALOG_RESET", "OK|RESET")
    show(term, "CATALOG?", "CAT|1|1|Lapte|L|550|10|2")

    show(term, "STORE:1", "OK|STORE")   # las placa in starea initiala pentru GUI

    term.close()
    print("\nTest terminat. Verifica si ecranul LCD.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
