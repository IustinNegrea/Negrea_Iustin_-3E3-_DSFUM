# Casa de marcat — DSFUM Lab 9

Arduino Uno + LCD Keypad Shield = **sursa de adevăr**. Pythonul e doar o oglindă
care trimite comenzi și desenează ce primește înapoi.

## Pornire

1. Închide Serial Monitor / orice alt program care folosește COM6.
2. Apasă butonul **Reset** de pe placă (sau reconectă USB-ul).
3. `py L9\python\gui.py`

`Serial Monitor` și GUI-ul **nu pot rula simultan** — un singur proces poate deține portul.

## Catalogul („baza de date")

Nu e SQLite și nici JSON. E un tabel compact în **EEPROM**-ul Arduino-ului
(1024 octeți), cu valorile din fabrică ținute în flash (`PROGMEM`) ca fallback:

```
header (5 octeti): 'C' 'M' '9' versiune numarProduse
inregistrare (22 octeti):
  id(1) | magazin(1) | unitate(1) | activ(1) | nume(12) | pretCent(4) | pas(2)
```

Încape **32 de produse** (`5 + 32*22 = 709` octeți). La prima pornire EEPROM-ul
e gol, deci se copiază automat cele 8 produse din fabrică. `CATALOG_RESET`
reface această copie. Datele rămân după restart și după reîncărcarea firmware-ului.

Unități: `0 = buc`, `1 = kg` (unitate minoră = 1 g), `2 = L` (unitate minoră = 1 cL).
Pasul `0` înseamnă „folosește pasul unității" (buc 1, kg 100 g, L 10 cL).

## Editorul de catalog (GUI)

Butoanele **Adauga / Editeaza / Sterge / Catalog complet** deschid fereastra
*Editor catalog*. Acolo vezi toate produsele din toate magazinele, cu ID, preț și pas.

| Câmp | Detaliu |
|---|---|
| Nume | maxim 12 caractere ASCII; diacriticele sunt transliterate (`ă` → `a`) |
| Magazin | 1 Alimentară, 2 Farmacie, 3 Magazin |
| Unitate | `buc`, `kg`, `L` |
| Preț/unitate | RON, cu `.` sau `,`; se convertește în cenți |
| Pas | în unități minore; `0` = pasul implicit al unității |

La editare se schimbă doar fișa produsului. Liniile deja adăugate în bon își
păstrează prețul din momentul vânzării (corect pentru un bon). La ștergere,
produsul dispare și din coș, ca să nu apară nume `?` în bon.

## Căutare

- **Locală, instantanee:** casuta *cauta* de deasupra listei filtrează produsele
  magazinului curent după nume sau unitate.
- **Pe Arduino:** în editor, butonul *Cauta pe Arduino* trimite `FIND:<text>` și
  afișează rezultatele din **toate** magazinele (căutare case-insensitive în nume).
- **Protocol:** `CATALOG?` întoarce tot catalogul, `FIND:<text>` întoarce numai
  potrivirile, ambele sub forma `CAT|id|store|nume|unit|pret|pas|dec` + `END`.

## Protocolul serial (115200, 8N1, linii cu `\n`)

| PC → Arduino | Arduino → PC |
|---|---|
| `PING` | `PONG` |
| `STATE?` | `STATE\|store\|id\|qty\|mod\|linii\|totalCos\|totalLinie\|ultimulBon` |
| `LIST?` | `LIST\|store`, `ITEM\|…`, `END` |
| `CART?` | `LINE\|…`, `CART_TOTAL\|…`, `END` |
| `RAW?` | `RAW:<valoare A0>` |
| `CATALOG?` / `FIND:<text>` | `CAT\|…`, `END` |
| `ITEMADD:<store>\|<nume>\|<unit>\|<pret>\|<pas>` | `OK\|ITEMADD` / `ERR:FIELDS` / `ERR:FULL` |
| `ITEMEDIT:<id>\|…` | `OK\|ITEMEDIT` / `ERR:NOTFOUND` |
| `ITEMDEL:<id>` | `OK\|ITEMDEL` / `ERR:NOTFOUND` |
| `CATALOG_RESET` | `OK\|RESET` |
| `STORE:<id>`, `SEL:<id>`, `QTY:<minor>` | `OK\|…` / `ERR:…` |
| `INC`, `DEC`, `NEXT`, `PREV`, `ADD`, `CLOSE` | `OK\|…`, `CLOSED\|<total>` |

Banii sunt `uint32` în cenți, cantitatea e `uint32` în unități minore — nu se
folosește niciun `float`. Limită: 1000 kg (1.000.000 unități minore).

## Teste

```
py L9\python\test_protocol.py    # protocol + CRUD + 100 kg
py L9\python\selftest_gui.py     # GUI, cautare, editor, regresii
```

Ambele lasă catalogul în starea din fabrică la final.
