"""Interfata grafica pentru casa de marcat.

Toata logica (catalog, unitati, cos, bani) sta pe Arduino.
Acest script DOAR trimite comenzi si afiseaza ce primeste inapoi.

Ruleaza: py L9/python/gui.py
"""
import time
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import serial
import tkinter as tk
from tkinter import messagebox, ttk

PORT = "COM6"
BAUD = 115200
MAGAZINE = {1: "Alimentara", 2: "Farmacie", 3: "Magazin"}
POLL_MS = 600


class Link:
    """Client serial minimal: o comanda -> liniile de raspuns."""

    def __init__(self, port=PORT, baud=BAUD):
        self.ser = serial.Serial(port, baud, timeout=0.2)
        time.sleep(2.0)                      # reset bootloader la deschidere
        self.ser.reset_input_buffer()

    def cmd(self, text, wait=0.12):
        self.ser.reset_input_buffer()
        self.ser.write((text + "\n").encode("utf-8"))
        time.sleep(wait)
        out = []
        while self.ser.in_waiting:
            line = self.ser.readline().decode("utf-8", errors="replace").strip()
            if line:
                out.append(line)
        return out

    def close(self):
        self.ser.close()


def fmt_money(cents):
    return f"{cents // 100}.{cents % 100:02d} RON"


def fmt_qty(minor, dec):
    if dec == 0:
        return str(minor)
    s = str(minor).rjust(dec + 1, "0")
    return s[:-dec] + "." + s[-dec:]


def ascii_name(text):
    """Nume ASCII de maximum 12 caractere (LCD-ul nu afiseaza diacritice)."""
    s = unicodedata.normalize("NFKD", str(text).strip())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = "".join(c if 32 <= ord(c) < 127 and c != "|" else " " for c in s)
    return " ".join(s.split())[:12]


def parse_cents(text):
    """Pret din RON (cu '.' sau ',') in centi, ca pe Arduino."""
    v = Decimal(str(text).strip().replace(",", "."))
    return int((v * 100).to_integral_value(rounding=ROUND_HALF_UP))


# Codurile raman scurte pe fir (protocolul e stabil), dar interfata le explica.
ERROR_TEXT = {
    "PHANTOM": "Produsul selectat nu mai exista in acest magazin. Alege alt produs sau reincarca catalogul.",
    "QTY0": "Nu ai setat nicio cantitate. Apasa '+' sau scrie o valoare in campul 'Valoare directa'.",
    "STORE": "Magazin necunoscut. Alege Alimentara, Farmacie sau Magazin.",
    "FIELDS": "Datele produsului sunt incomplete sau invalide. Verifica numele, magazinul, unitatea, pretul si pasul.",
    "NOTFOUND": "Produsul nu mai exista in catalog. Reincarca lista si reincearca.",
    "CMD": "Arduino nu recunoaste aceasta comanda.",
    "CARTFULL": "Cosul este plin (maximum 12 linii). Inchide bonul si reincearca.",
    "CATFULL": "Catalogul este plin (maximum 32 de produse). Sterge un produs sau reseteaza catalogul.",
}


def describe_error(line, command=""):
    """Traduce 'ERR:COD' intr-un mesaj inteligibil pentru utilizator."""
    code = line.split(":", 1)[1].strip() if line.startswith("ERR:") else line.strip()
    if code == "FULL":     # acelasi cod pentru cos si pentru catalog
        code = "CATFULL" if str(command).startswith("ITEMADD") else "CARTFULL"
    text = ERROR_TEXT.get(code, "Arduino a raportat o eroare necunoscuta.")
    return "%s (%s)" % (text, code)


def describe_serial_error(exc, port):
    """Explica erorile de port, mai ales pe cea de 'access denied'."""
    text = str(exc)
    low = text.lower()
    if "denied" in low or "acces" in low:
        return ("Portul %s este folosit deja de alt program.\n"
                "Inchide Serial Monitor sau cealalta fereastra a aplicatiei, apoi reincearca." % port)
    if "could not open" in low or "not found" in low or "no such" in low:
        return "Nu gasesc portul %s. Verifica cablul USB si driverul placii." % port
    return "Nu pot deschide portul %s:\n%s" % (port, text)


class App:
    def __init__(self, root, link):
        self.root = root
        self.link = link
        self.products = {}       # id -> (nume, unitate, pret, pas, zecimale)
        self.order = []
        self.store = 1
        self.selected = None
        self.qty = 0
        self.cart_total = 0
        self.last_closed = None      # ultimul total de bon primit de la Arduino
        self.catalog_store = None    # magazinul pentru care e valid self.products
        self.search_var = tk.StringVar()
        self.catalog_win = None
        self.last_error = ""         # ultimul mesaj tradus, folosit si in dialog
        self._updating = False

        self.root.title("Casa de marcat - DSFUM Lab 9")
        self.root.geometry("850x520")
        self._build()
        self.reload_catalog()
        self.refresh()
        self._poll()

    # ---------- UI ----------
    def _build(self):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")

        ttk.Label(top, text="Magazin:").pack(side="left")
        self.store_var = tk.StringVar()
        self.store_box = ttk.Combobox(
            top, textvariable=self.store_var, state="readonly", width=22,
            values=[f"{k} - {v}" for k, v in MAGAZINE.items()])
        self.store_box.current(0)
        self.store_box.pack(side="left", padx=6)
        self.store_box.bind("<<ComboboxSelected>>", self.on_store)
        ttk.Label(top, text="(butoanele de pe LCD schimba si ele starea)").pack(side="left", padx=10)

        mid = ttk.Frame(self.root, padding=8)
        mid.pack(fill="both", expand=True)

        left = ttk.Frame(mid)
        left.pack(side="left", fill="both", expand=True)
        ttk.Label(left, text="Produse disponibile").pack(anchor="w")

        search = ttk.Frame(left)
        search.pack(fill="x", pady=(2, 4))
        ttk.Entry(search, textvariable=self.search_var, width=20).pack(side="left")
        self.search_var.trace_add("write", lambda *_: self.apply_filter())
        ttk.Button(search, text="x", width=3,
                   command=lambda: self.search_var.set("")).pack(side="left", padx=4)
        ttk.Label(search, text="cauta").pack(side="left")

        self.prod_tree = ttk.Treeview(left, columns=("nume", "um", "pret", "pas"),
                                      show="headings", height=13)
        for col, text, width in (("nume", "Produs", 150), ("um", "UM", 50),
                                 ("pret", "Pret/unitate", 100), ("pas", "Pas (+/-)", 95)):
            self.prod_tree.heading(col, text=text)
            self.prod_tree.column(col, width=width)
        self.prod_tree.pack(fill="both", expand=True)
        self.prod_tree.bind("<<TreeviewSelect>>", self.on_product)

        edit_bar = ttk.Frame(left)
        edit_bar.pack(fill="x", pady=4)
        ttk.Button(edit_bar, text="Adauga", width=9,
                   command=lambda: self.open_catalog("add")).pack(side="left", padx=(0, 4))
        ttk.Button(edit_bar, text="Editeaza", width=9,
                   command=lambda: self.open_catalog("edit")).pack(side="left", padx=4)
        ttk.Button(edit_bar, text="Sterge", width=8,
                   command=self.delete_selected_product).pack(side="left", padx=4)
        ttk.Button(edit_bar, text="Catalog complet", width=14,
                   command=lambda: self.open_catalog("all")).pack(side="left", padx=4)

        right = ttk.Frame(mid)
        right.pack(side="right", fill="both", expand=True, padx=(12, 0))
        ttk.Label(right, text="Cos").pack(anchor="w")
        self.cart_tree = ttk.Treeview(right, columns=("produs", "cant", "valoare"),
                                      show="headings", height=14)
        for col, text, width in (("produs", "Produs", 150), ("cant", "Cant.", 110),
                                 ("valoare", "Valoare", 100)):
            self.cart_tree.heading(col, text=text)
            self.cart_tree.column(col, width=width)
        self.cart_tree.pack(fill="both", expand=True)
        self.total_lbl = ttk.Label(right, text="TOTAL: 0.00 RON",
                                   font=("Consolas", 12, "bold"))
        self.total_lbl.pack(anchor="e", pady=4)

        bot = ttk.Frame(self.root, padding=8)
        bot.pack(fill="x")
        ttk.Label(bot, text="Cantitate:").pack(side="left")
        ttk.Button(bot, text=" - ", width=4, command=lambda: self.send("DEC")).pack(side="left", padx=4)
        self.qty_lbl = ttk.Label(bot, text="0", width=16, font=("Consolas", 11))
        self.qty_lbl.pack(side="left")
        ttk.Button(bot, text=" + ", width=4, command=lambda: self.send("INC")).pack(side="left", padx=4)

        ttk.Label(bot, text="  Valoare directa:").pack(side="left", padx=(14, 2))
        self.qty_entry = ttk.Entry(bot, width=10)
        self.qty_entry.pack(side="left")
        ttk.Button(bot, text="Seteaza", command=self.on_direct_qty).pack(side="left", padx=4)

        ttk.Button(bot, text="Adauga in cos", command=self.on_add).pack(side="left", padx=(20, 4))
        ttk.Button(bot, text="Inchide bon", command=self.on_close).pack(side="left", padx=4)

        self.status = ttk.Label(self.root, text="Conectat la COM6", padding=(8, 4),
                                foreground="#256029")
        self.status.pack(fill="x")

    # ---------- Date de la Arduino ----------
    def reload_catalog(self):
        """Reincarca lista de produse si memoreaza magazinul pentru care e valida."""
        lines = self.link.cmd("LIST?")
        produse = {}
        order = []
        catalog_store = self.catalog_store
        for line in lines:
            p = line.split("|")
            if p[0] == "LIST" and len(p) == 2:
                catalog_store = int(p[1])
            elif len(p) == 7 and p[0] == "ITEM":
                pid = int(p[1])
                produse[pid] = (p[2], p[3], int(p[4]), int(p[5]), int(p[6]))
                order.append(pid)
        self.catalog_store = catalog_store
        self.products = produse
        self.order = order

        self.apply_filter()

    def apply_filter(self, *_):
        """Cautare locala, instantanee, in produsele magazinului curent."""
        term = self.search_var.get().strip().casefold()
        for row in self.prod_tree.get_children():
            self.prod_tree.delete(row)
        for pid in self.order:
            nume, um, pret, pas, dec = self.products[pid]
            if term and term not in nume.casefold() and term not in um.casefold():
                continue
            self.prod_tree.insert(
                "", "end", iid=str(pid),
                values=(nume, um, fmt_money(pret), fmt_qty(pas, dec) + " " + um))

    def refresh(self):
        state = self.link.cmd("STATE?")
        for line in state:
            p = line.split("|")
            if p[0] == "STATE" and len(p) == 9:
                self.store = int(p[1])
                self.selected = int(p[2]) if p[2] != "0" else None
                self.qty = int(p[3])
                # p[4]=mod, p[5]=nr linii, p[6]=total cos, p[7]=total linie, p[8]=ultimul bon
                closed = int(p[8])
                if self.last_closed is not None and closed != self.last_closed and closed > 0:
                    self.notify_closed(closed)
                self.last_closed = closed
                val = f"{self.store} - {MAGAZINE.get(self.store, '?')}"
                if self.store_var.get() != val:
                    self.store_var.set(val)     # nu declanseaza <<ComboboxSelected>>

        # Cache-ul de produse e valid DOAR pentru magazinul din STATE.
        # Daca s-a schimbat (inclusiv de pe butoane), il reincarcam automat.
        if self.catalog_store != self.store:
            self.reload_catalog()

        cart = self.link.cmd("CART?")
        self.cart_total = 0
        linii = []
        for line in cart:
            p = line.split("|")
            if p[0] == "LINE" and len(p) == 7:
                linii.append((int(p[1]), int(p[2]), p[3], int(p[5]), int(p[6])))
            elif p[0] == "CART_TOTAL":
                self.cart_total = int(p[1])

        # Daca un id din cos nu e in cache, lista e veche -> o reincarcam o data.
        if any(pid not in self.products for pid, *_ in linii):
            self.reload_catalog()

        for row in self.cart_tree.get_children():
            self.cart_tree.delete(row)
        for pid, minor, um, val, dec in linii:
            nume = self.products[pid][0] if pid in self.products else f"#{pid}"
            self.cart_tree.insert("", "end",
                                  values=(nume, fmt_qty(minor, dec) + " " + um,
                                          fmt_money(val)))

        self.total_lbl.config(text="TOTAL: " + fmt_money(self.cart_total))
        dec = self.products.get(self.selected, ("", "", 0, 0, 0))[4]
        um = self.products.get(self.selected, ("", "", 0, 0, 0))[1]
        self.qty_lbl.config(text=fmt_qty(self.qty, dec) + (" " + um if um else ""))

        #Sincronizare selectie fara a declansa <<TreeviewSelect>> in mod repetat
        curent = self.prod_tree.selection()
        dorit = str(self.selected) if self.selected is not None else ""
        if (curent[0] if curent else "") != dorit:
            self._updating = True
            if dorit and dorit in self.prod_tree.get_children():
                self.prod_tree.selection_set(dorit)
                self.prod_tree.focus(dorit)
            else:
                self.prod_tree.selection_remove(*self.prod_tree.get_children())
            # evenimentul virtual e livrat mai tarziu, deci eliberam flagul in idle
            self.root.after_idle(self._clear_updating)

    # ---------- Catalog editabil (EEPROM pe Arduino) ----------
    def catalog_cmd(self, text, wait=0.25):
        lines = self.link.cmd(text, wait=wait)
        err = next((l for l in lines if l.startswith("ERR:")), None)
        if err:
            self.last_error = describe_error(err, text)
            self.status.config(text=self.last_error, foreground="#a12020")
            return False, lines
        self.last_error = ""
        self.status.config(text="OK: " + text[:40], foreground="#256029")
        return True, lines

    def load_catalog_items(self, text="CATALOG?"):
        """Citeste tot catalogul (sau rezultatele FIND) de pe Arduino."""
        ok, lines = self.catalog_cmd(text, wait=0.4)
        items = []
        if ok:
            for line in lines:
                p = line.split("|")
                if len(p) == 8 and p[0] == "CAT":
                    items.append((int(p[1]), int(p[2]), p[3], p[4],
                                  int(p[5]), int(p[6]), int(p[7])))
        return items

    def delete_selected_product(self):
        pid = self.selected
        if pid is None:
            messagebox.showwarning("Catalog", "Selecteaza mai intai un produs.")
            return
        nume = self.products.get(pid, ("?",))[0]
        if not messagebox.askyesno("Catalog", f"Stergi produsul {nume} (id {pid})?"):
            return
        ok, _ = self.catalog_cmd(f"ITEMDEL:{pid}")
        if ok:
            self.reload_catalog()
            self.refresh()

    def open_catalog(self, mode="all"):
        """Fereastra de editare: add / edit / all."""
        if self.catalog_win is not None and self.catalog_win.winfo_exists():
            self.catalog_win.lift()
            return
        dlg = tk.Toplevel(self.root)
        self.catalog_win = dlg
        dlg.title("Editor catalog - Casa de marcat")
        dlg.geometry("840x560")
        dlg.transient(self.root)
        dlg.protocol("WM_DELETE_WINDOW", lambda: self._close_catalog(dlg))

        top = ttk.Frame(dlg, padding=6)
        top.pack(fill="x")
        dlg.search_var = tk.StringVar()
        ttk.Entry(top, textvariable=dlg.search_var, width=26).pack(side="left")
        ttk.Button(top, text="Cauta pe Arduino",
                   command=lambda: self._dlg_arduino_search(dlg)).pack(side="left", padx=4)
        ttk.Button(top, text="Arata tot",
                   command=lambda: self._dlg_reload(dlg)).pack(side="left", padx=4)

        dlg.tree = ttk.Treeview(
            dlg, columns=("id", "magazin", "nume", "um", "pret", "pas"),
            show="headings", height=11)
        for col, text, width in (("id", "ID", 45), ("magazin", "Magazin", 105),
                                 ("nume", "Produs", 190), ("um", "UM", 55),
                                 ("pret", "Pret/unitate", 115), ("pas", "Pas", 100)):
            dlg.tree.heading(col, text=text)
            dlg.tree.column(col, width=width)
        dlg.tree.pack(fill="both", expand=True, padx=6)
        dlg.tree.bind("<<TreeviewSelect>>", lambda _: self._dlg_from_tree(dlg))
        dlg.search_var.trace_add("write", lambda *_: self._dlg_render(dlg))

        form = ttk.LabelFrame(dlg, text="Detalii produs", padding=6)
        form.pack(fill="x", padx=6, pady=6)
        dlg.v_id = tk.StringVar()
        dlg.v_name = tk.StringVar()
        dlg.v_store = tk.StringVar()
        dlg.v_unit = tk.StringVar(value="L")
        dlg.v_price = tk.StringVar()
        dlg.v_step = tk.StringVar(value="0")

        ttk.Label(form, text="Nume:").grid(row=0, column=0, sticky="w")
        ttk.Entry(form, textvariable=dlg.v_name, width=16).grid(row=0, column=1)
        ttk.Label(form, text="Magazin:").grid(row=0, column=2, sticky="w", padx=(8, 0))
        ttk.Combobox(form, textvariable=dlg.v_store, state="readonly", width=18,
                     values=[f"{k} - {v}" for k, v in MAGAZINE.items()]).grid(row=0, column=3)
        ttk.Label(form, text="Unitate:").grid(row=1, column=0, sticky="w")
        ttk.Combobox(form, textvariable=dlg.v_unit, state="readonly", width=13,
                     values=["buc", "kg", "L"]).grid(row=1, column=1)
        ttk.Label(form, text="Pret/unitate:").grid(row=1, column=2, sticky="w", padx=(8, 0))
        ttk.Entry(form, textvariable=dlg.v_price, width=12).grid(row=1, column=3)
        ttk.Label(form, text="Pas (0 = implicit):").grid(row=2, column=0, sticky="w")
        ttk.Entry(form, textvariable=dlg.v_step, width=8).grid(row=2, column=1)
        ttk.Label(form, textvariable=dlg.v_id, width=10).grid(row=2, column=3)

        bar = ttk.Frame(dlg, padding=6)
        bar.pack(fill="x")
        ttk.Button(bar, text="Adauga produs", width=16,
                   command=lambda: self._dlg_save(dlg, new=True)).pack(side="left", padx=3)
        ttk.Button(bar, text="Salveaza modificarile", width=20,
                   command=lambda: self._dlg_save(dlg, new=False)).pack(side="left", padx=3)
        ttk.Button(bar, text="Sterge", width=8,
                   command=lambda: self._dlg_delete(dlg)).pack(side="left", padx=3)
        ttk.Button(bar, text="Reset fabrica", width=14,
                   command=lambda: self._dlg_reset(dlg)).pack(side="left", padx=3)
        ttk.Button(bar, text="Inchide",
                   command=lambda: self._close_catalog(dlg)).pack(side="right", padx=3)

        dlg.msg = ttk.Label(dlg, text="", padding=(8, 4))
        dlg.msg.pack(fill="x")

        self._dlg_reload(dlg)
        if mode in ("edit", "all") and self.selected is not None:
            item = next((it for it in dlg.items if it[0] == self.selected), None)
            if item:
                dlg.tree.selection_set(str(item[0]))
                self._dlg_from_tree(dlg)
        if mode == "add":
            dlg.v_name.set("")
            dlg.v_price.set("")

    def _close_catalog(self, dlg):
        dlg.destroy()
        if self.catalog_win is dlg:
            self.catalog_win = None

    def _dlg_reload(self, dlg):
        dlg.items = self.load_catalog_items()
        self._dlg_render(dlg)

    def _dlg_render(self, dlg):
        term = dlg.search_var.get().strip().casefold()
        for row in dlg.tree.get_children():
            dlg.tree.delete(row)
        for it in dlg.items:
            pid, store, name, unit, price, step, dec = it
            if term and term not in name.casefold() and term not in str(pid):
                continue
            dlg.tree.insert("", "end", iid=str(pid),
                            values=(pid, MAGAZINE.get(store, "?"), name, unit,
                                    fmt_money(price), fmt_qty(step, dec) + " " + unit))

    def _dlg_arduino_search(self, dlg):
        text = ascii_name(dlg.search_var.get())
        if not text:
            dlg.msg.config(text="Scrie ceva in casuta de cautare.", foreground="#a12020")
            return
        dlg.items = self.load_catalog_items("FIND:" + text)
        self._dlg_render(dlg)
        dlg.msg.config(text="%d rezultat(e) de pe Arduino pentru '%s'" % (len(dlg.items), text),
                       foreground="#1a4d8f")

    def _dlg_from_tree(self, dlg):
        sel = dlg.tree.selection()
        if not sel:
            return
        pid = int(sel[0])
        item = next((it for it in dlg.items if it[0] == pid), None)
        if not item:
            return
        _, store, name, unit, price, step, dec = item
        dlg.v_id.set("ID %d" % pid)
        dlg.v_name.set(name)
        dlg.v_store.set("%d - %s" % (store, MAGAZINE.get(store, "?")))
        dlg.v_unit.set(unit)
        dlg.v_price.set("%d.%02d" % (price // 100, price % 100))
        dlg.v_step.set(str(step))

    def _dlg_payload(self, dlg):
        name = ascii_name(dlg.v_name.get())
        if not name:
            raise ValueError("Numele nu poate fi gol (maxim 12 caractere ASCII).")
        store = int(dlg.v_store.get().split(" ")[0])
        price = parse_cents(dlg.v_price.get())
        if price < 0 or price > 1000000:
            raise ValueError("Pretul trebuie sa fie intre 0 si 10000.00 RON.")
        try:
            step = int(dlg.v_step.get() or 0)
        except ValueError:
            raise ValueError("Pasul trebuie sa fie un numar intreg.")
        if step < 0 or step > 100000:
            raise ValueError("Pasul e prea mare.")
        return "%d|%s|%s|%d|%d" % (store, name, dlg.v_unit.get(), price, step)

    def _dlg_save(self, dlg, new):
        if not new and not dlg.v_id.get():
            dlg.msg.config(text="Selecteaza un produs pentru editare.", foreground="#a12020")
            return
        try:
            payload = self._dlg_payload(dlg)
        except (ValueError, InvalidOperation) as e:
            dlg.msg.config(text=str(e), foreground="#a12020")
            return
        if new:
            cmd = "ITEMADD:" + payload
        else:
            cmd = "ITEMEDIT:" + dlg.v_id.get().replace("ID ", "") + "|" + payload
        ok, _ = self.catalog_cmd(cmd, wait=0.3)
        if ok:
            self._dlg_reload(dlg)
            self.reload_catalog()
            self.refresh()
            dlg.msg.config(text="Salvat in EEPROM.", foreground="#256029")
        else:
            dlg.msg.config(text=self.last_error, foreground="#a12020")

    def _dlg_delete(self, dlg):
        pid = dlg.v_id.get().replace("ID ", "")
        if not pid:
            dlg.msg.config(text="Selecteaza un produs pentru stergere.", foreground="#a12020")
            return
        if not messagebox.askyesno("Catalog", "Stergi produsul ID %s?" % pid):
            return
        ok, _ = self.catalog_cmd("ITEMDEL:" + pid, wait=0.3)
        if ok:
            self._dlg_reload(dlg)
            self.reload_catalog()
            self.refresh()
            dlg.msg.config(text="Produs sters.", foreground="#256029")
        else:
            dlg.msg.config(text=self.last_error, foreground="#a12020")

    def _dlg_reset(self, dlg):
        if not messagebox.askyesno("Catalog", "Revin la cele 8 produse din fabrica?"):
            return
        ok, _ = self.catalog_cmd("CATALOG_RESET", wait=0.7)
        if ok:
            self._dlg_reload(dlg)
            self.reload_catalog()
            self.refresh()
            dlg.msg.config(text="Catalog restaurat.", foreground="#256029")
        else:
            dlg.msg.config(text=self.last_error, foreground="#a12020")

    # ---------- Actiuni ----------
    def _clear_updating(self):
        self._updating = False

    def send(self, cmd):
        r = self.link.cmd(cmd)
        for line in r:
            if line.startswith("ERR:"):
                self.last_error = describe_error(line, cmd)
                self.status.config(text=self.last_error, foreground="#a12020")
                return
        self.last_error = ""
        self.status.config(text="OK: " + cmd, foreground="#256029")
        self.refresh()

    def on_product(self, _event):
        if self._updating:
            return
        sel = self.prod_tree.selection()
        if sel:
            pid = int(sel[0])
            if pid == self.selected:      # selectia vine de la Arduino, nu retrimitem
                return
            self.send("SEL:" + str(pid))

    def on_store(self, _event):
        sid = int(self.store_var.get().split(" ")[0])
        self.send(f"STORE:{sid}")   # refresh() din send() reincarca si catalogul

    def on_direct_qty(self):
        if self.selected is None:
            messagebox.showwarning("Casa de marcat", "Selecteaza mai intai un produs.")
            return
        dec = self.products[self.selected][4]
        try:
            val = Decimal(self.qty_entry.get().replace(",", "."))
            minor = int((val * (10 ** dec)).to_integral_value(rounding=ROUND_HALF_UP))
        except (InvalidOperation, ValueError):
            messagebox.showerror("Casa de marcat", "Cantitatea trebuie sa fie un numar.")
            return
        self.send(f"QTY:{max(0, minor)}")
        self.qty_entry.delete(0, "end")

    def on_add(self):
        self.send("ADD")

    def notify_closed(self, total):
        """Afiseaza notificarea indiferent daca bonul a fost inchis din GUI sau de pe LCD."""
        self.status.config(text="Bon inchis: " + fmt_money(total), foreground="#1a4d8f")
        messagebox.showinfo("Bon de casa", "Total: " + fmt_money(total))

    def on_close(self):
        # Notificarea vine din refresh() prin STATE, deci aceeasi cursa ca butonul fizic
        self.send("CLOSE")

    def _poll(self):
        if not self.root.winfo_exists():
            return
        try:
            self.refresh()
        except serial.SerialException as e:
            self.status.config(text="Conexiunea cu Arduino s-a pierdut. Verifica cablul USB. (" + str(e) + ")",
                               foreground="#a12020")
        if self.root.winfo_exists():
            self.root.after(POLL_MS, self._poll)


def main():
    try:
        link = Link()
    except serial.SerialException as e:
        messagebox.showerror("Casa de marcat", describe_serial_error(e, PORT))
        return
    root = tk.Tk()
    App(root, link)
    root.mainloop()
    link.close()


if __name__ == "__main__":
    main()
