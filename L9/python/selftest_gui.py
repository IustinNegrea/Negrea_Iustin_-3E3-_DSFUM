"""Smoke-test GUI: construieste fereastra, face refresh, apoi o inchide."""
import tkinter as tk

import gui


def step(msg):
    print(msg, flush=True)


step("1. creez Tk")
root = tk.Tk()
step("2. deschis seriala")
link = gui.Link()
step("3. construiesc App")
app = gui.App(root, link)
step("4. produse: " + str(list(app.products.keys())))
step("5. total: " + str(app.cart_total))


def check(msg, cond):
    step(("OK   " if cond else "FAIL ") + msg)


# Regresie: magazinul se schimba "in afara" GUI-ului, exact ca in bug-ul raportat
app.link.cmd("STORE:2")
app.refresh()
check("catalog reincarcat la Farmacie: " + str(sorted(app.products)),
      sorted(app.products) == [6, 7])

app.link.cmd("STORE:1")
app.link.cmd("SEL:1")
app.link.cmd("QTY:100")
app.link.cmd("ADD")
app.refresh()
check("catalog reincarcat la Alimentara: " + str(sorted(app.products)),
      sorted(app.products) == [1, 2, 3, 4, 5])
step("cos: " + str([app.cart_tree.item(r)["values"]
                    for r in app.cart_tree.get_children()]))

# Cautare locala (casuta de deasupra listei)
app.search_var.set("oua")
app.apply_filter()
nume = [app.prod_tree.item(r)["values"][0] for r in app.prod_tree.get_children()]
check("cautare 'oua' -> " + str(nume), nume == ["Oua"])
app.search_var.set("")
app.apply_filter()
check("cautare goala -> toate produsele", len(app.prod_tree.get_children()) == 5)
check("ascii_name('Cafea ă ') -> " + repr(gui.ascii_name("Cafea ă ")),
      gui.ascii_name("Cafea ă ") == "Cafea a")
check("parse_cents('12,50') -> " + str(gui.parse_cents("12,50")),
      gui.parse_cents("12,50") == 1250)

# Editorul de catalog vorbeste exact acelasi protocol ca dialogul
ok, _ = app.catalog_cmd("ITEMADD:1|Cafea|L|999|20")
check("ITEMADD", ok)
gasite = app.load_catalog_items("FIND:cafea")
check("FIND:cafea -> " + str(gasite), len(gasite) == 1)
pid_nou = gasite[0][0]
ok, _ = app.catalog_cmd("ITEMEDIT:%d|1|Cafea|L|777|20" % pid_nou)
gasite = app.load_catalog_items("FIND:cafea")
check("ITEMEDIT pret 777", ok and gasite[0][4] == 777)

# Stergerea unui produs aflat in cos trebuie sa curete linia din bon
app.link.cmd("SEL:%d" % pid_nou)
app.link.cmd("QTY:20")
app.link.cmd("ADD")
app.refresh()
check("cos dupa adaugare: 2 linii", len(app.cart_tree.get_children()) == 2)
ok, _ = app.catalog_cmd("ITEMDEL:%d" % pid_nou)
app.refresh()
check("cos dupa stergere: 1 linie", len(app.cart_tree.get_children()) == 1)

ok, _ = app.catalog_cmd("CATALOG_RESET", wait=0.7)
app.reload_catalog()
app.refresh()
check("CATALOG_RESET -> 8 produse", len(app.load_catalog_items()) == 8)

# Deschidem efectiv dialogul, ca in aplicatie
app.open_catalog("all")
dlg = app.catalog_win
check("dialog editor deschis", dlg is not None and dlg.winfo_exists())
check("dialogul vede 8 produse", len(dlg.tree.get_children()) == 8)
dlg.search_var.set("lapte")
app._dlg_arduino_search(dlg)
check("FIND din dialog -> " + str(len(dlg.tree.get_children())),
      len(dlg.tree.get_children()) == 1)
app._close_catalog(dlg)
check("dialog inchis", app.catalog_win is None)

# Eroarile apar in limbaj natural, nu ca ERR:COD
check("traducere QTY0", gui.describe_error("ERR:QTY0").startswith("Nu ai setat"))
check("FULL in cos -> CARTFULL", "CARTFULL" in gui.describe_error("ERR:FULL", "ADD"))
check("FULL in catalog -> CATFULL",
      "CATFULL" in gui.describe_error("ERR:FULL", "ITEMADD:1|X|buc|1|0"))
app.send("SEL:8")     # Tigari exista, dar nu in Alimentara
check("eroare reala PHANTOM tradusa: " + app.last_error,
      "Produsul selectat" in app.last_error)
app.send("ADD")       # fara cantitate setata
check("eroare reala QTY0 tradusa: " + app.last_error,
      "cantitate" in app.last_error.lower())

_orig_poll = app._poll
_nr = [0]


def _poll_debug():
    _nr[0] += 1
    step("   poll #" + str(_nr[0]))
    _orig_poll()
    if _nr[0] >= 3:
        root.quit()


app._poll = _poll_debug
root.after(300, root.quit)
step("6. mainloop")
root.mainloop()
step("7. dupa mainloop")
link.close()
step("GUI OK")
