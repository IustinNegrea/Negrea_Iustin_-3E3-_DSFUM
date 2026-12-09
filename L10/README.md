# SD Manager — DSFUM Lab 10

Arduino Uno + TFT LCD Shield 2.4" (MCUFRIEND, controler **SPFD5408**) + microSD
pe shield. **Arduino este sursa de adevăr**: cardul SD stă la el, iar el ține
directorul curent, listează/citește/scrie/caută și desenează pe TFT.
Pythonul este doar o interfață grafică ce trimite comenzi și citește răspunsurile.

## Pornire

1. Închide Serial Monitor / orice alt program care folosește COM7.
2. Apasă butonul **Reset** de pe placă (sau reconectează USB-ul).
3. `py L10\python\gui.py`

`Serial Monitor` și GUI-ul **nu pot rula simultan** — un singur proces poate
deține portul. La deschiderea portului placa se resetează, deci se așteaptă ~2,5 s.

## Ce se vede pe TFT

- **sus:** calea curentă (`/`, `/MUZICA`, …);
- **mijloc:** lista de fișiere/foldere (12 rânduri), cu rândul selectat evidențiat;
- **jos:** detaliile elementului selectat (nume, tip, mărime).

Lista, selecția și scroll-ul de pe TFT sunt comandate **doar din Python**
(`SEL`, `SCROLL`); nu există touch.

## Hardware (pinii shield-ului)

| Semnal | Pin |
|---|---|
| TFT D0–D7 | 8, 9, 2, 3, 4, 5, 6, 7 |
| LCD_RD / WR / RS(DC) / CS / RST | A0 / A1 / A2 / A3 / A4 |
| microSD CS / MOSI / MISO / SCK | 10 / 11 / 12 / 13 |

Biblioteci: `MCUFRIEND_kbv` 3.0.0, `Adafruit GFX` 2.0.0, `SD` 1.3.0.

> **Notă flash:** placa are 2 KB de bootloader protejat, deci aplicația trebuie
> să încapă în **30.720 B** (nu 32.256). Firmware-ul folosește ~29,9 KB.
> Pentru a elibera RAM/flash, din `Adafruit_GFX.h` au fost scoase include-urile
> `Adafruit_I2CDevice.h` / `Adafruit_SPIDevice.h` (nu sunt folosite de
> MCUFRIEND); asta elimină și biblioteca `Wire` (~100 B RAM, ~1 KB flash).

## Protocolul serial (115200, 8N1, linii cu `\n`)

| PC → Arduino | Arduino → PC |
|---|---|
| `PING` | `PONG` |
| `PWD` | `PWD\|<cale>` |
| `LS` | `F\|<nume>\|D\|F\|<mărime>` … `END\|<count>` |
| `CD\|<cale>` | `PWD\|<cale>` / `ERR:NOENT` / `ERR:NOTDIR` |
| `MKDIR\|<nume>` | `OK\|MKDIR` / `ERR:EXIST` |
| `RMDIR\|<nume>` | `OK\|RMDIR` / `ERR:NOTEMPTY` / `ERR:NOTDIR` |
| `RM\|<nume>` | `OK\|RM` / `ERR:ISDIR` / `ERR:NOENT` |
| `READ\|<nume>` | `D\|<hex>` … `END\|<bytes>` / `ERR:TOOBIG` |
| `WRITE\|<nume>\|<n>` | `READY`, apoi date brute, apoi `OK\|WRITE\|<n>` |
| `APPEND\|<nume>\|<n>` | `READY`, apoi date brute, apoi `OK\|APPEND\|<n>` |
| `FIND\|<text>` | `H\|<nume>\|D\|F\|<mărime>` … `END\|<count>` |
| `SEL\|<nume>` | `OK\|SEL\|<index>` |
| `SCROLL\|<delta>` | `OK\|SCROLL\|<index>` |

Coduri de eroare: `ARGS`, `LONG`, `NOENT`, `EXIST`, `NOTDIR`, `ISDIR`, `IO`,
`NOCARD`, `CMD`, `TOOBIG`, `NOTEMPTY`.

### Transferul de date (WRITE / APPEND)

1. PC: `WRITE|NUME.TXT|123`
2. Arduino: `READY` (a deschis fișierul)
3. PC trimite **blocuri de maxim 32 octeți**; după fiecare bloc Arduino
   răspunde cu **un byte `.`** (ACK). PC-ul trimite următorul bloc doar după ACK.
4. La final Arduino: `OK|WRITE|123` (sau `ERR:IO`).

ACK-ul per bloc face transferul robust: dacă un bloc nu ajunge, PC-ul nu
avansează, iar erorile de card sunt raportate imediat.

## Detalii de implementare

- Numele sunt **8.3** (max 8 + `.` + 3), majuscule; GUI-ul propune automat un
  nume valid la încărcare.
- `WRITE` **trunchiază** fișierul (`O_CREAT | O_TRUNC`); `APPEND` adaugă la final.
- `READ` are limită de 64 KB (`ERR:TOOBIG`).
- `RMDIR` șterge doar foldere **goale** (`ERR:NOTEMPTY`).
- Redenumirea/copierea nu sunt implementate pe Arduino (lipsă flash/RAM); se pot
  face din PC.
- Clasa `File` din SD 1.3.0 **nu are destructor**, deci buclele de listare
  folosesc mereu `File e = dir.openNextFile();` într-un bloc nou și `e.close()`,
  niciodată atribuire peste un `File` existent (ar pierde memoria).
- `tft.setRotation(3)` este folosit pentru orientarea corectă a textului.

## Teste

```
py L10\python\test_protocol.py   # protocol + scriere/citire/append + erori + 20 x LS
```

Testul creează folderul `T10TMP`, scrie și citește un fișier, verifică APPEND,
căutarea, selecția, scroll-ul și cazurile de eroare, apoi șterge tot ce a creat.
