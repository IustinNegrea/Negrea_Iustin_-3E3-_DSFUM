/*
 * SD Manager - DSFUM Lab 10
 * Arduino UNO + TFT LCD Shield 2.4" (MCUFRIEND, SPFD5408) + microSD pe shield.
 *
 * Arduino este SURSA DE ADEVAR: cardul SD este la el, iar el tine
 * directorul curent, listeaza, citeste, scrie, cauta si deseneaza pe TFT.
 * Python-ul este doar o interfata grafica ce trimite comenzi si citeste
 * raspunsurile (oglindeste pe laptop ce face Arduino).
 *
 * TFT (landscape 320x240):
 *   - sus: calea curenta
 *   - mijloc: lista de fisiere/foldere (12 randuri), cu selectie si scroll
 *   - jos: detaliile fisierului selectat (nume, tip, marime)
 *
 * Protocol serial (115200, linii terminate cu \n):
 *   PC -> ARD : PING | PWD | LS | CD|<cale> | MKDIR|<nume> | RMDIR|<nume>
 *               RM|<nume> | READ|<nume> | WRITE|<nume>|<n> | APPEND|<nume>|<n>
 *               FIND|<text> | SEL|<nume> | SCROLL|<delta>
 *   ARD -> PC : PONG | PWD|<cale> | OK|<actiune>[|<val>] | ERR:<cod>
 *               F|<nume>|D|F|<marime> ... END|<count>
 *               D|<hex> ... END|<bytes>            (READ)
 *               H|<cale>|D|F|<marime> ... END|<count>   (FIND)
 *               READY                              (inainte de bytes la WRITE)
 *
 * La WRITE/APPEND, dupa comanda Arduino raspunde READY, apoi PC-ul trimite
 * exact <n> octeti bruti (urmati eventual de \n, ignorat).
 *
 * Nota: din lipsa de flash/RAM pe ATmega328P, redenumirea si copierea
 * fisierelor nu sunt implementate pe Arduino; se pot face din PC.
 */

#include <Arduino.h>
#include <MCUFRIEND_kbv.h>
#include <SD.h>

MCUFRIEND_kbv tft;
// ---------------------------------------------------------------- ecran
// TFT_ID: 0 = citeste automat ID-ul driverului. Daca imaginea ramane gresita,
//         pune manual 0x9341 (ILI9341) sau 0x5408 (SPFD5408).
// TFT_ROTATION: 1 sau 3 (ambele landscape). Daca textul apare rasturnat,
//               incearca cealalta valoare.
#define TFT_ID        0
#define TFT_ROTATION  1
// ---------------------------------------------------------------- configurare
#define SD_CS        10
#define MAX_PATH     48
#define LINE_MAX     64
#define LIST_ROWS    12
#define ROW_H        12
#define LIST_Y       25
#define DETAIL_Y     172
#define SCR_W        320
#define SCR_H        240
#define MAX_READ     65536UL

#define C_BG         0x0000
#define C_HDR        0x001F
#define C_HDR_TXT    0xFFFF
#define C_ROW_SEL    0x049F
#define C_DIR        0xFFE0
#define C_FILE       0xFFFF
#define C_DETAIL     0x1082
#define C_SEP        0x4208
#define C_MUTED      0x8C71
#define C_OK         0x07E0
#define C_ERR        0xF800

// ---------------------------------------------------------------- stare globala
static char cwd[MAX_PATH]       = "/";
static char line[LINE_MAX];
static char statusMsg[32]       = "Pornit. Alege un fisier.";
static char detailName[13]      = "";
static uint32_t detailSize      = 0;
static bool detailIsDir         = false;
static bool sdOk                = false;
static int16_t selIndex         = -1;
static int16_t scrollTop        = 0;
static int16_t totalEntries     = 0;

static char emptyArgs[1] = { 0 };
static char* argsGlobal = emptyArgs;

enum ErrCode {
  E_ARGS, E_LONG, E_NOENT, E_EXIST, E_NOTDIR, E_ISDIR,
  E_IO, E_NOCARD, E_CMD, E_TOOBIG, E_NOTEMPTY
};

// ---------------------------------------------------------------- utilitare
static void sendErr(uint8_t code) {
  Serial.print(F("ERR:"));
  switch (code) {
    case E_ARGS:     Serial.println(F("ARGS")); break;
    case E_LONG:     Serial.println(F("LONG")); break;
    case E_NOENT:    Serial.println(F("NOENT")); break;
    case E_EXIST:    Serial.println(F("EXIST")); break;
    case E_NOTDIR:   Serial.println(F("NOTDIR")); break;
    case E_ISDIR:    Serial.println(F("ISDIR")); break;
    case E_IO:       Serial.println(F("IO")); break;
    case E_NOCARD:   Serial.println(F("NOCARD")); break;
    case E_TOOBIG:   Serial.println(F("TOOBIG")); break;
    case E_NOTEMPTY: Serial.println(F("NOTEMPTY")); break;
    default:         Serial.println(F("CMD")); break;
  }
}

static uint32_t parseULong(const char* s) {
  uint32_t v = 0;
  while (*s >= '0' && *s <= '9') {
    v = v * 10 + (uint32_t)(*s - '0');
    s++;
  }
  return v;
}

static int32_t parseLong(const char* s) {
  bool neg = false;
  if (*s == '-') { neg = true; s++; }
  else if (*s == '+') s++;
  uint32_t v = parseULong(s);
  return neg ? -(int32_t)v : (int32_t)v;
}

static void printHexByte(uint8_t b) {
  uint8_t hi = b >> 4, lo = b & 15;
  Serial.print((char)(hi < 10 ? '0' + hi : 'A' + hi - 10));
  Serial.print((char)(lo < 10 ? '0' + lo : 'A' + lo - 10));
}

/* Copiaza "in" peste "out" normalizand "." si "..".
   Daca "in" e absolut, porneste din "/", altfel din "base".
   Intoarce false daca rezultatul depaseste MAX_PATH. */
static bool normalizePath(const char* base, const char* in, char* out) {
  if (in[0] == '/') {
    out[0] = '/'; out[1] = 0;
  } else {
    size_t bl = strlen(base);
    if (bl >= MAX_PATH) return false;
    memcpy(out, base, bl + 1);
  }

  const char* p = in;
  while (*p) {
    while (*p == '/') p++;
    if (!*p) break;
    const char* q = p;
    while (*q && *q != '/') q++;
    size_t tl = (size_t)(q - p);

    if (tl == 2 && p[0] == '.' && p[1] == '.') {
      size_t ol = strlen(out);
      while (ol > 1 && out[ol - 1] != '/') ol--;
      if (ol > 1) ol--;
      out[ol] = 0;
    } else if (!(tl == 1 && p[0] == '.')) {
      size_t ol = strlen(out);
      if (ol + 1 + tl >= MAX_PATH) return false;
      if (ol == 0 || out[ol - 1] != '/') out[ol++] = '/';
      memcpy(out + ol, p, tl);
      out[ol + tl] = 0;
    }
    p = q;
  }
  if (out[0] == 0) { out[0] = '/'; out[1] = 0; }
  return true;
}

static bool makePath(const char* name, char* out) {
  return normalizePath(cwd, name, out);
}

static bool containsCI(const char* hay, const char* needle) {
  if (!*needle) return true;
  size_t nl = strlen(needle);
  for (const char* p = hay; *p; p++) {
    size_t i = 0;
    while (i < nl && p[i] &&
           tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i])) i++;
    if (i == nl) return true;
  }
  return false;
}

static void setStatus(const char* msg) {
  strncpy(statusMsg, msg, sizeof(statusMsg) - 1);
  statusMsg[sizeof(statusMsg) - 1] = 0;
}

// ---------------------------------------------------------------- TFT
static void drawFooter() {
  tft.fillRect(0, 229, SCR_W, SCR_H - 229, C_BG);
  tft.setTextSize(1);
  tft.setTextColor(C_MUTED, C_BG);
  tft.setCursor(4, 231);
  tft.print(statusMsg);
}

static void drawHeader() {
  tft.fillRect(0, 0, SCR_W, 24, C_HDR);
  tft.drawFastHLine(0, 24, SCR_W, C_SEP);
  tft.setTextSize(2);
  tft.setTextColor(C_HDR_TXT, C_HDR);
  tft.setCursor(4, 4);
  tft.print(cwd);
}

static void drawRow(uint8_t row, const char* name, bool isDir,
                    uint32_t size, bool sel) {
  int16_t y = LIST_Y + row * ROW_H;
  uint16_t bg = sel ? C_ROW_SEL : C_BG;
  tft.fillRect(0, y, SCR_W, ROW_H - 1, bg);
  tft.setTextSize(1);
  tft.setTextColor(isDir ? C_DIR : C_FILE, bg);
  tft.setCursor(4, y + 2);
  tft.print(isDir ? F("[D] ") : F("[F] "));
  tft.print(name);
  if (isDir) {
    tft.print('/');
  } else {
    tft.setTextColor(C_MUTED, bg);
    tft.setCursor(SCR_W - 70, y + 2);
    tft.print((unsigned long)size);
  }
}

/* Atentie: clasa File din SD 1.3.0 nu are destructor, deci un obiect
   temporar (ex. "e = dir.openNextFile()") pierde memoria alocata.
   Initializam mereu o variabila noua si o inchidem explicit. */
static void countEntries() {
  totalEntries = 0;
  File dir = SD.open(cwd);
  if (!dir) return;
  for (;;) {
    File e = dir.openNextFile();
    if (!e) break;
    totalEntries++;
    e.close();
  }
  dir.close();
}

static void clampSelection() {
  if (totalEntries == 0) {
    selIndex = -1;
    scrollTop = 0;
    return;
  }
  if (selIndex < 0) selIndex = 0;
  if (selIndex >= totalEntries) selIndex = totalEntries - 1;

  if (selIndex < scrollTop) scrollTop = selIndex;
  if (selIndex >= scrollTop + LIST_ROWS) scrollTop = selIndex - LIST_ROWS + 1;

  int16_t maxTop = totalEntries - LIST_ROWS;
  if (maxTop < 0) maxTop = 0;
  if (scrollTop > maxTop) scrollTop = maxTop;
  if (scrollTop < 0) scrollTop = 0;
}

static void drawList() {
  tft.fillRect(0, LIST_Y, SCR_W, LIST_ROWS * ROW_H, C_BG);
  detailName[0] = 0;
  detailSize = 0;
  detailIsDir = false;

  File dir = SD.open(cwd);
  if (!dir) return;

  int16_t idx = 0, row = 0;
  for (;;) {
    File e = dir.openNextFile();
    if (!e) break;
    bool isDir = e.isDirectory();
    uint32_t sz = e.size();

    if (idx >= scrollTop && row < LIST_ROWS) {
      drawRow(row, e.name(), isDir, sz, idx == selIndex);
      row++;
    }
    if (idx == selIndex) {
      strncpy(detailName, e.name(), sizeof(detailName) - 1);
      detailName[sizeof(detailName) - 1] = 0;
      detailIsDir = isDir;
      detailSize = sz;
    }
    idx++;
    e.close();
  }
  dir.close();

  for (; row < LIST_ROWS; row++) {
    tft.fillRect(0, LIST_Y + row * ROW_H, SCR_W, ROW_H - 1, C_BG);
  }
}

static void drawDetails() {
  tft.fillRect(0, DETAIL_Y, SCR_W, SCR_H - DETAIL_Y - 14, C_DETAIL);
  tft.drawFastHLine(0, DETAIL_Y - 1, SCR_W, C_SEP);

  tft.setTextSize(1);
  tft.setTextColor(C_FILE, C_DETAIL);
  tft.setCursor(4, 180);
  if (detailName[0]) {
    tft.print(F("SELECTAT: "));
    tft.print(detailName);

    tft.setTextColor(C_MUTED, C_DETAIL);
    tft.setCursor(4, 202);
    if (detailIsDir) {
      tft.print(F("Folder"));
    } else {
      tft.print(F("Fisier, "));
      tft.print((unsigned long)detailSize);
      tft.print(F(" B"));
    }
  } else {
    tft.print(F("(folder gol)"));
  }
}

static void redrawAll() {
  drawHeader();
  countEntries();
  clampSelection();
  drawList();
  drawDetails();
  drawFooter();
}

// ---------------------------------------------------------------- I/O serial
static uint32_t readExact(uint32_t n, File& f) {
  uint8_t buf[32];
  uint32_t left = n, done = 0;
  while (left > 0) {
    uint32_t chunk = left > sizeof(buf) ? sizeof(buf) : left;
    uint32_t got = 0;
    unsigned long start = millis();
    while (got < chunk) {
      int c = Serial.read();
      if (c >= 0) {
        buf[got++] = (uint8_t)c;
      } else if (millis() - start > 5000UL) {
        return done;
      }
    }
    if (f.write(buf, chunk) != chunk) return done;
    Serial.write('.');          // ACK: PC-ul trimite urmatorul bloc doar dupa asta
    done += chunk;
    left -= chunk;
  }
  delay(2);
  while (Serial.available()) {
    int c = Serial.peek();
    if (c == '\n' || c == '\r') Serial.read();
    else break;
  }
  return done;
}

// ---------------------------------------------------------------- comenzi
static void cmdLs() {
  File dir = SD.open(cwd);
  if (!dir) { sendErr(E_IO); return; }

  uint16_t count = 0;
  for (;;) {
    File e = dir.openNextFile();
    if (!e) break;
    Serial.print(F("F|"));
    Serial.print(e.name());
    Serial.print('|');
    Serial.print(e.isDirectory() ? 'D' : 'F');
    Serial.print('|');
    Serial.println((unsigned long)e.size());
    count++;
    e.close();
  }
  dir.close();
  Serial.print(F("END|"));
  Serial.println(count);
}

static void cmdCd() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }

  File d = SD.open(path);
  if (!d) { sendErr(E_NOENT); return; }
  if (!d.isDirectory()) { d.close(); sendErr(E_NOTDIR); return; }
  d.close();

  strncpy(cwd, path, MAX_PATH - 1);
  cwd[MAX_PATH - 1] = 0;
  selIndex = 0;
  scrollTop = 0;
  setStatus("Folder deschis");
  redrawAll();

  Serial.print(F("PWD|"));
  Serial.println(cwd);
}

static void cmdMkdir() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }
  File d = SD.open(path);
  if (d) { d.close(); sendErr(E_EXIST); return; }
  if (!SD.mkdir(path)) { sendErr(E_IO); return; }
  setStatus("Folder creat");
  redrawAll();
  Serial.println(F("OK|MKDIR"));
}

static void cmdRm() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }

  File f = SD.open(path);
  if (!f) { sendErr(E_NOENT); return; }
  bool isDir = f.isDirectory();
  f.close();
  if (isDir) { sendErr(E_ISDIR); return; }
  if (!SD.remove(path)) { sendErr(E_IO); return; }

  setStatus("Fisier sters");
  redrawAll();
  Serial.println(F("OK|RM"));
}

static bool dirIsEmpty(const char* path) {
  File d = SD.open(path);
  if (!d) return false;
  File e = d.openNextFile();
  bool empty = !e;
  if (e) e.close();
  d.close();
  return empty;
}

static void cmdRmdir() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }

  File d = SD.open(path);
  if (!d) { sendErr(E_NOENT); return; }
  bool isDir = d.isDirectory();
  d.close();
  if (!isDir) { sendErr(E_NOTDIR); return; }
  if (!dirIsEmpty(path)) { sendErr(E_NOTEMPTY); return; }
  if (!SD.rmdir(path)) { sendErr(E_IO); return; }

  setStatus("Folder sters");
  redrawAll();
  Serial.println(F("OK|RMDIR"));
}

static void cmdRead() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }

  File f = SD.open(path);
  if (!f) { sendErr(E_NOENT); return; }
  if (f.isDirectory()) { f.close(); sendErr(E_ISDIR); return; }

  uint32_t sz = f.size();
  if (sz > MAX_READ) { f.close(); sendErr(E_TOOBIG); return; }

  uint8_t buf[32];
  while (true) {
    int n = f.read(buf, sizeof(buf));
    if (n <= 0) break;
    Serial.print(F("D|"));
    for (int i = 0; i < n; i++) printHexByte(buf[i]);
    Serial.println();
  }
  f.close();
  Serial.print(F("END|"));
  Serial.println((unsigned long)sz);
}

static void cmdWrite(bool append) {
  char* bar = strchr(argsGlobal, '|');
  if (!bar) { sendErr(E_ARGS); return; }
  *bar = 0;
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }
  if (bar[1] < '0' || bar[1] > '9') { sendErr(E_ARGS); return; }
  uint32_t n = parseULong(bar + 1);

  char path[MAX_PATH];
  if (!makePath(argsGlobal, path)) { sendErr(E_LONG); return; }

  File f = SD.open(path, append ? FILE_WRITE
                                : (O_READ | O_WRITE | O_CREAT | O_TRUNC));
  if (!f) { sendErr(E_IO); return; }

  Serial.println(F("READY"));
  uint32_t got = readExact(n, f);
  f.close();

  if (got != n) {
    setStatus("Eroare la scriere");
    drawFooter();
    sendErr(E_IO);
    return;
  }

  setStatus(append ? "Adaugat in fisier" : "Fisier scris");
  redrawAll();
  Serial.print(F("OK|"));
  Serial.print(append ? F("APPEND") : F("WRITE"));
  Serial.print('|');
  Serial.println((unsigned long)got);
}

static void cmdFind() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }

  File dir = SD.open(cwd);
  if (!dir) { sendErr(E_IO); return; }

  uint16_t count = 0;
  for (;;) {
    File e = dir.openNextFile();
    if (!e) break;
    if (containsCI(e.name(), argsGlobal)) {
      Serial.print(F("H|"));
      Serial.print(e.name());
      Serial.print('|');
      Serial.print(e.isDirectory() ? 'D' : 'F');
      Serial.print('|');
      Serial.println((unsigned long)e.size());
      count++;
    }
    e.close();
  }
  dir.close();

  setStatus("Cautare terminata");
  drawFooter();
  Serial.print(F("END|"));
  Serial.println(count);
}

static void cmdSel() {
  if (!argsGlobal[0]) { sendErr(E_ARGS); return; }

  File dir = SD.open(cwd);
  if (!dir) { sendErr(E_IO); return; }

  int16_t idx = 0, found = -1;
  for (;;) {
    File e = dir.openNextFile();
    if (!e) break;
    if (strcmp(e.name(), argsGlobal) == 0) {
      found = idx;
      e.close();
      break;
    }
    idx++;
    e.close();
  }
  dir.close();

  if (found < 0) { sendErr(E_NOENT); return; }

  selIndex = found;
  countEntries();
  clampSelection();
  drawList();
  drawDetails();
  drawFooter();

  Serial.print(F("OK|SEL|"));
  Serial.println(selIndex);
}

static void cmdScroll() {
  long d = parseLong(argsGlobal);
  if (d == 0) { sendErr(E_ARGS); return; }

  countEntries();
  if (totalEntries == 0) { sendErr(E_NOENT); return; }

  if (selIndex < 0) selIndex = 0;
  selIndex += d;
  clampSelection();
  drawList();
  drawDetails();
  drawFooter();

  Serial.print(F("OK|SCROLL|"));
  Serial.println(selIndex);
}

// ---------------------------------------------------------------- parser
static void handleLine(char* s) {
  char* bar = strchr(s, '|');
  if (bar) { *bar = 0; argsGlobal = bar + 1; }
  else argsGlobal = emptyArgs;

  if (strcmp(s, "PING") == 0) { Serial.println(F("PONG")); return; }
  if (strcmp(s, "PWD") == 0) {
    Serial.print(F("PWD|"));
    Serial.println(cwd);
    return;
  }
  if (!sdOk) { sendErr(E_NOCARD); return; }

  if (strcmp(s, "LS") == 0)      { cmdLs(); return; }
  if (strcmp(s, "CD") == 0)      { cmdCd(); return; }
  if (strcmp(s, "MKDIR") == 0)   { cmdMkdir(); return; }
  if (strcmp(s, "RM") == 0)      { cmdRm(); return; }
  if (strcmp(s, "RMDIR") == 0)   { cmdRmdir(); return; }
  if (strcmp(s, "READ") == 0)    { cmdRead(); return; }
  if (strcmp(s, "WRITE") == 0)   { cmdWrite(false); return; }
  if (strcmp(s, "APPEND") == 0)  { cmdWrite(true); return; }
  if (strcmp(s, "FIND") == 0)    { cmdFind(); return; }
  if (strcmp(s, "SEL") == 0)     { cmdSel(); return; }
  if (strcmp(s, "SCROLL") == 0)  { cmdScroll(); return; }

  sendErr(E_CMD);
}

static bool readLine() {
  static uint8_t len = 0;
  static bool overflow = false;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      line[len] = 0;
      len = 0;
      if (overflow) {
        overflow = false;
        sendErr(E_LONG);
        return false;
      }
      return true;
    }
    if (len < LINE_MAX - 1) line[len++] = c;
    else overflow = true;
  }
  return false;
}

// ---------------------------------------------------------------- setup/loop
void setup() {
  Serial.begin(115200);

  uint16_t id = TFT_ID ? TFT_ID : tft.readID();
  if (id == 0 || id == 0xFFFF || id == 0xD3D3) id = 0x9341;  // fallback ILI9341
  tft.begin(id);
  tft.setRotation(TFT_ROTATION);
  tft.fillScreen(C_BG);

  tft.setTextSize(2);
  tft.setTextColor(C_HDR_TXT, C_BG);
  tft.setCursor(10, 40);
  tft.print(F("SD Manager"));

  sdOk = SD.begin(SD_CS);

  Serial.println(F("BOOT|SDManager"));
  Serial.print(F("CARD|"));
  Serial.println(sdOk ? F("OK") : F("FAIL"));

  if (!sdOk) {
    setStatus("CARD SD LIPSA / INIT ESUAT");
    tft.setTextColor(C_ERR, C_BG);
    tft.setCursor(10, 100);
    tft.print(F("SD: FAIL"));
    drawFooter();
    return;
  }

  tft.setTextColor(C_OK, C_BG);
  tft.setCursor(10, 100);
  tft.print(F("SD: OK"));

  strcpy(cwd, "/");
  selIndex = 0;
  scrollTop = 0;
  setStatus("SD OK. Alege un fisier.");
  redrawAll();
}
void loop() {
  if (readLine()) {
    if (line[0]) handleLine(line);
  }
}
