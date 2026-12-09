#!/usr/bin/env python3
"""
SD Manager (PC) - manager de fisiere pentru cardul SD din adaptorul Arduino.
Arduino executa operatiile pe card; aplicatia trimite comenzi pe serial.
Ecranul TFT se actualizeaza automat dupa fiecare comanda.
"""

import os
import queue
import re
import threading
import time
from functools import partial
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import serial
from serial.tools import list_ports

BAUD = 115200
CHUNK = 32  # trebuie sa fie <= dimensiunea buf[] din readExact (Arduino)
NAME_RE = re.compile(r"^[A-Z0-9_\-]{1,8}(\.[A-Z0-9_\-]{1,3})?$")  # nume 8.3

ERRORS = {
    "ARGS": "Argumente gresite",
    "LONG": "Cale prea lunga",
    "NOENT": "Fisierul sau folderul nu exista",
    "EXIST": "Exista deja",
    "NOTDIR": "Nu este folder",
    "ISDIR": "Este folder, nu fisier",
    "IO": "Eroare de I/O pe card",
    "NOCARD": "Cardul SD lipseste sau nu a fost initializat",
    "CMD": "Comanda necunoscuta",
    "TOOBIG": "Fisierul depaseste 64 KB (limita de citire)",
    "NOTEMPTY": "Folderul nu este gol",
}


class SDError(Exception):
    pass


def clean_83(name):
    n = name.strip().upper()
    return n if NAME_RE.match(n) else None


def to_83(base):
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"[^A-Za-z0-9_]", "", stem)[:8].upper() or "FILE"
    ext = re.sub(r"[^A-Za-z0-9]", "", ext[1:])[:3].upper()
    return stem + ("." + ext if ext else "")


# ----------------------------------------------------------------- protocol
class SDClient:
    """Vorbeste cu Arduino prin protocolul serial. Thread-safe prin lock."""

    def __init__(self):
        self.ser = None
        self.lock = threading.RLock()
        self.cwd = "/"

    @property
    def connected(self):
        return self.ser is not None and self.ser.is_open

    def open(self, port):
        self.close()
        self.ser = serial.Serial(port, BAUD, timeout=2, write_timeout=5)
        try:
            time.sleep(2.5)  # Arduino se reseteaza la deschiderea portului
            for _ in range(20):
                line = self._line()
                if line.startswith("CARD|"):
                    break
            else:
                raise SDError("Arduino nu raspunde. Verifica portul si sketch-ul.")
            if line != "CARD|OK":
                raise SDError(ERRORS["NOCARD"])
            self.cwd = self.pwd()
        except Exception:
            self.close()
            raise

    def close(self):
        if self.ser is not None:
            self.ser.close()
            self.ser = None

    # --- nivel scazut
    def _send(self, line):
        self.ser.write((line + "\n").encode("ascii"))

    def _line(self):
        raw = self.ser.readline()
        if not raw:
            raise SDError("Arduino nu raspunde (timeout)")
        return raw.decode("ascii", errors="replace").strip()

    @staticmethod
    def _check(line):
        if line.startswith("ERR:"):
            code = line[4:]
            raise SDError(ERRORS.get(code, code))
        return line

    def _cmd(self, line):
        with self.lock:
            self._send(line)
            return self._check(self._line())

    # --- comenzi
    def pwd(self):
        return self._cmd("PWD").split("|", 1)[1]

    def cd(self, name):
        self.cwd = self._cmd(f"CD|{name}").split("|", 1)[1]
        return self.cwd

    def ls(self):
        with self.lock:
            self._send("LS")
            entries = []
            while True:
                line = self._check(self._line())
                if line.startswith("END|"):
                    break
                p = line.split("|")
                if p[0] == "F" and len(p) == 4:
                    entries.append({"name": p[1], "dir": p[2] == "D", "size": int(p[3])})
            return entries

    def mkdir(self, name):
        self._cmd(f"MKDIR|{name}")

    def rm(self, name):
        self._cmd(f"RM|{name}")

    def rmdir(self, name):
        self._cmd(f"RMDIR|{name}")

    def find(self, text):
        with self.lock:
            self._send(f"FIND|{text}")
            results = []
            while True:
                line = self._check(self._line())
                if line.startswith("END|"):
                    break
                p = line.split("|")
                if p[0] == "H" and len(p) == 4:
                    results.append({"name": p[1], "dir": p[2] == "D", "size": int(p[3])})
            return results

    def read(self, name):
        with self.lock:
            self._send(f"READ|{name}")
            buf = bytearray()
            while True:
                line = self._check(self._line())
                if line.startswith("D|"):
                    buf += bytes.fromhex(line[2:])
                elif line.startswith("END|"):
                    break
            return bytes(buf)

    def write(self, name, data, append=False, progress=None):
        cmd = "APPEND" if append else "WRITE"
        with self.lock:
            self._send(f"{cmd}|{name}|{len(data)}")
            first = self._check(self._line())
            if first != "READY":
                raise SDError(f"Raspuns neasteptat: {first}")

            for i in range(0, len(data), CHUNK):
                block = data[i:i + CHUNK]
                self.ser.write(block)
                ack = self.ser.read(1)
                if ack != b".":
                    rest = (ack + self.ser.readline()).decode("ascii", errors="replace")
                    if "ERR:" in rest:
                        self._check(rest[rest.index("ERR:"):].strip())
                    raise SDError("Arduino nu a confirmat blocul (eroare pe card)")
                if progress:
                    progress(min(i + CHUNK, len(data)), len(data))

            resp = self._check(self._line())
            if not resp.startswith("OK|"):
                raise SDError(f"Raspuns neasteptat: {resp}")


# ----------------------------------------------------------------- GUI
class App:
    def __init__(self, root):
        self.root = root
        self.sd = SDClient()
        self.q = queue.Queue()      # rezultate din threaduri -> thread-ul principal
        self.busy = False
        self.entries = {}

        root.title("SD Manager")
        root.geometry("780x580")
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self._refresh_ports()
        self._update_buttons()
        self.root.after(50, self._pump)

    # ------------------------------------------------------------- UI
    def _build_ui(self):
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="Port:").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(top, textvariable=self.port_var, width=12, state="readonly")
        self.port_box.pack(side="left", padx=4)
        ttk.Button(top, text="Reimprospateaza", command=self._refresh_ports).pack(side="left")
        self.conn_btn = ttk.Button(top, text="Conecteaza", command=self._toggle_connect)
        self.conn_btn.pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="Deconectat")
        ttk.Label(top, textvariable=self.status_var).pack(side="left")

        nav = ttk.Frame(self.root, padding=(6, 0))
        nav.pack(fill="x")
        ttk.Label(nav, text="Cale:").pack(side="left")
        self.path_var = tk.StringVar(value="/")
        ttk.Label(nav, textvariable=self.path_var, font=("Consolas", 10, "bold")).pack(side="left", padx=4)
        self.up_btn = ttk.Button(nav, text="Sus (..)", command=lambda: self._cd(".."))
        self.up_btn.pack(side="right")
        self.reload_btn = ttk.Button(nav, text="Reincarca", command=self._reload)
        self.reload_btn.pack(side="right", padx=4)

        mid = ttk.Frame(self.root, padding=6)
        mid.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(mid, columns=("tip", "size"), selectmode="browse")
        self.tree.heading("#0", text="Nume")
        self.tree.heading("tip", text="Tip")
        self.tree.heading("size", text="Marime (B)")
        self.tree.column("#0", width=300)
        self.tree.column("tip", width=90, anchor="center")
        self.tree.column("size", width=110, anchor="e")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda e: self._open_selected())

        actions = ttk.Frame(mid, padding=(8, 0))
        actions.pack(side="left", fill="y")
        self.action_btns = []
        for text, cmd in [
            ("Deschide", self._open_selected),
            ("Folder nou", self._mkdir),
            ("Sterge", self._delete),
            ("Descarca pe PC", self._download),
            ("Incarca pe card", self._upload),
            ("Adauga la fisier", self._append),
            ("Previzualizare", self._preview),
            ("Cauta", self._find),
        ]:
            b = ttk.Button(actions, text=text, command=cmd, width=18)
            b.pack(pady=2, fill="x")
            self.action_btns.append(b)

        bottom = ttk.Frame(self.root, padding=6)
        bottom.pack(fill="x")
        self.progress = ttk.Progressbar(bottom, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        self.log_box = tk.Text(self.root, height=8, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="x", padx=6, pady=(0, 6))

    def _log(self, msg):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", time.strftime("%H:%M:%S ") + msg + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _refresh_ports(self):
        ports = [p.device for p in list_ports.comports()]
        self.port_box["values"] = ports
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])

    def _update_buttons(self):
        on = self.sd.connected
        self.conn_btn.configure(text="Deconecteaza" if on else "Conecteaza",
                                state="disabled" if self.busy else "normal")
        self.status_var.set(f"Conectat ({self.port_var.get()})" if on else "Deconectat")
        state = "normal" if (on and not self.busy) else "disabled"
        for b in self.action_btns + [self.up_btn, self.reload_btn]:
            b.configure(state=state)

    # ------------------------------------------------------- threading
    def _pump(self):
        """Ruleaza pe thread-ul GUI actiunile puse in coada de workere."""
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        self.root.after(50, self._pump)

    def _run(self, label, func, done=None):
        """Executa func in background; done(rezultat) ruleaza pe thread-ul GUI."""
        if self.busy:
            self._log("Asteapta terminarea operatiei curente.")
            return
        self.busy = True
        self._update_buttons()
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self._log(f"{label}...")

        def worker():
            try:
                result = func()
            except Exception as exc:
                self.q.put(partial(self._finish, label, None, None, exc))
            else:
                self.q.put(partial(self._finish, label, done, result, None))

        threading.Thread(target=worker, daemon=True).start()

    def _finish(self, label, done, result, exc):
        self.busy = False
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress["value"] = 0
        if exc is not None:
            self._log(f"EROARE: {exc}")
            messagebox.showerror("Eroare", str(exc))
        elif done:
            done(result)
        self._update_buttons()

    def _progress_cb(self, sent, total):
        pct = int(sent * 100 / total) if total else 100
        self.q.put(partial(self._set_progress, pct))

    def _set_progress(self, pct):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress["value"] = pct

    # ------------------------------------------------------ conexiune
    def _toggle_connect(self):
        if self.sd.connected:
            self.sd.close()
            self.tree.delete(*self.tree.get_children())
            self.entries = {}
            self.path_var.set("/")
            self._log("Deconectat.")
            self._update_buttons()
            return
        port = self.port_var.get()
        if not port:
            messagebox.showwarning("Port", "Alege un port COM.")
            return
        self._run(f"Conectare la {port}", lambda: self.sd.open(port),
                  done=lambda _: self._reload())

    # ------------------------------------------------------ navigare
    def _reload(self):
        self._run("Citire director", self.sd.ls, done=self._fill_tree)

    def _fill_tree(self, entries):
        self.entries = {e["name"]: e for e in entries}
        self.tree.delete(*self.tree.get_children())
        for e in sorted(entries, key=lambda x: (not x["dir"], x["name"].lower())):
            self.tree.insert(
                "", "end", iid=e["name"],
                text=e["name"] + ("/" if e["dir"] else ""),
                values=("Folder" if e["dir"] else "Fisier", "" if e["dir"] else e["size"]),
            )
        self.path_var.set(self.sd.cwd)
        self._log(f"{len(entries)} elemente in {self.sd.cwd}")

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Selectie", "Selecteaza mai intai un element.")
            return None
        return self.entries.get(sel[0])

    def _open_selected(self):
        e = self._selected()
        if not e:
            return
        if e["dir"]:
            self._cd(e["name"])
        else:
            self._preview()

    def _cd(self, name):
        self._run(f"Cd {name}", lambda: self.sd.cd(name), done=lambda _: self._reload())

    # ------------------------------------------------------ operatii
    def _mkdir(self):
        raw = simpledialog.askstring("Folder nou", "Nume (max 8 caractere):", parent=self.root)
        name = clean_83(raw or "")
        if not name:
            if raw:
                messagebox.showerror("Nume invalid", "Numele trebuie sa fie 8.3 (max 8 + . + 3).")
            return
        self._run(f"Creez folderul {name}", lambda: self.sd.mkdir(name),
                  done=lambda _: self._reload())

    def _delete(self):
        e = self._selected()
        if not e:
            return
        kind = "folderul (trebuie sa fie gol)" if e["dir"] else "fisierul"
        if not messagebox.askyesno("Confirmare", f"Stergi {kind} {e['name']}?"):
            return
        func = (lambda: self.sd.rmdir(e["name"])) if e["dir"] else (lambda: self.sd.rm(e["name"]))
        self._run(f"Sterg {e['name']}", func, done=lambda _: self._reload())

    def _download(self):
        e = self._selected()
        if not e or e["dir"]:
            return
        path = filedialog.asksaveasfilename(initialfile=e["name"].lower(), title="Salveaza pe PC")
        if not path:
            return

        def done(data):
            with open(path, "wb") as f:
                f.write(data)
            self._log(f"Salvat {len(data)} B in {path}")

        self._run(f"Descarc {e['name']}", lambda: self.sd.read(e["name"]), done=done)

    def _upload(self):
        self._send_local(append=False)

    def _append(self):
        e = self._selected()
        if not e or e["dir"]:
            return
        self._send_local(append=True, target=e["name"])

    def _send_local(self, append, target=None):
        src = filedialog.askopenfilename(title="Alege fisierul de pe PC")
        if not src:
            return
        with open(src, "rb") as f:
            data = f.read()

        if append:
            name = target
        else:
            base = os.path.basename(src)
            name = clean_83(base)
            if name is None:
                ans = simpledialog.askstring(
                    "Nume pe card",
                    f"'{base}' nu e compatibil 8.3.\nNume pe card (max 8 + . + 3):",
                    initialvalue=to_83(base), parent=self.root)
                name = clean_83(ans or "")
                if not name:
                    return
            if name in self.entries:
                if self.entries[name]["dir"]:
                    messagebox.showerror("Eroare", f"{name} este folder.")
                    return
                if not messagebox.askyesno("Suprascriere", f"{name} exista. Il suprascriu?"):
                    return

        label = ("Adaug in " if append else "Scriu ") + f"{name} ({len(data)} B)"
        self._run(label,
                  lambda: self.sd.write(name, data, append, self._progress_cb),
                  done=lambda _: self._reload())

    def _preview(self):
        e = self._selected()
        if not e or e["dir"]:
            return
        name = e["name"]

        def show(data):
            win = tk.Toplevel(self.root)
            win.title(name)
            win.geometry("600x400")
            txt = tk.Text(win, wrap="none", font=("Consolas", 10))
            txt.pack(fill="both", expand=True)
            txt.insert("1.0", data.decode("utf-8", errors="replace"))
            txt.configure(state="disabled")

        self._run(f"Citesc {name}", lambda: self.sd.read(name), done=show)

    def _find(self):
        text = simpledialog.askstring("Cautare", "Cauta in folderul curent:", parent=self.root)
        if not text:
            return

        def done(res):
            names = ", ".join(r["name"] for r in res) or "niciun rezultat"
            self._log(f"Gasit {len(res)}: {names}")

        self._run(f"Caut '{text}'", lambda: self.sd.find(text), done=done)

    # ------------------------------------------------------ inchidere
    def _on_close(self):
        self.sd.close()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
