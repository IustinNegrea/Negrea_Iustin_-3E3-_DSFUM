/*
 * Casa de marcat - DSFUM Lab 9
 * Arduino UNO + LCD Keypad Shield (RS=8, EN=9, D4..D7=4..7, butoane pe A0)
 *
 * Arduino este SURSA DE ADEVAR: catalogul, unitatile, cosul si calculele
 * stau aici. Python-ul este doar o interfata grafica ce trimite comenzi
 * si citeste starea.
 *
 * Protocol serial (115200, linii terminate cu \n):
 *   PC -> ARD : PING | STATE? | LIST? | CART? | RAW?
 *               STORE:<id> | SEL:<id> | QTY:<minor> | INC | DEC | NEXT | PREV
 *               ADD | CLOSE
 *               CATALOG? | FIND:<text> | ITEMADD:<store>|<nume>|<unit>|<pret>|<pas>
 *               ITEMEDIT:<id>|... | ITEMDEL:<id> | CATALOG_RESET
 *   ARD -> PC : PONG | STATE|... | ITEM|... / END | CAT|... / END | RAW:<val>
 *               OK|<act> | ERR:<cod> | CLOSED|<total> | READY|...
 *
 * Catalogul e editabil si persistent: valorile din fabrica stau in flash,
 * iar copia lucratoare se salveaza in EEPROM (supravietuieste la restart).
 */

#include <Arduino.h>
#include <avr/pgmspace.h>
#include <avr/eeprom.h>
#include <LiquidCrystal.h>

LiquidCrystal lcd(8, 9, 4, 5, 6, 7);

// Cantitatea maxima, in unitati minore (1.000.000 g = 1000 kg)
const uint32_t QTY_MAX = 1000000UL;

/* ---------------- Unitati de masura ---------------- */
struct UnitDef {
  char     label[4];
  uint8_t  decimals;   // cifre zecimale afisate
  uint16_t stepMinor;  // incrementul pe apasare, in unitati minore
};
const UnitDef UNITS[] PROGMEM = {
  { "buc", 0, 1   },   // 0: 1 bucata
  { "kg",  3, 100 },   // 1: unitate minora = 1 g, pas = 100 g
  { "L",   2, 10  }    // 2: unitate minora = 1 cL, pas = 10 cL
};

/* ---------------- Catalog: fabrica in flash, editabil in EEPROM ---------------- */
struct Product {
  uint8_t  id;
  char     name[13];
  uint8_t  unit;        // index in UNITS
  uint32_t priceCents;  // pret pe unitatea majora
  uint16_t stepMinor;   // 0 => foloseste pasul unitatii
  uint8_t  storeId;     // 1 = alimentara, 2 = farmacie, 3 = magazin
  uint8_t  active;
};

const Product PRODUCTS[] PROGMEM = {
  { 1, "Lapte",      2, 550,  0,  1, 1 },
  { 2, "Oua",        0, 60,   0,  1, 1 },
  { 3, "Carne pui",  1, 2890, 50, 1, 1 },  // override: 50 g in loc de 100 g
  { 4, "Paine",      0, 250,  0,  1, 1 },
  { 5, "Banane",     1, 590,  100,1, 1 },
  { 6, "Vitamina C", 0, 1200, 0,  2, 1 },
  { 7, "Alcool 70%", 2, 1500, 10, 2, 1 },
  { 8, "Tigari",     0, 1800, 0,  3, 1 }   // doar in magazin (store 3)
};
const uint8_t PRODUCT_COUNT = sizeof(PRODUCTS) / sizeof(PRODUCTS[0]);

/* ---------------- Catalog in EEPROM ----------------
 * Header: 5 octeti  'C' 'M' '9' versiune numarProduse
 * Inregistrare: 22 octeti  id | store | unit | activ | nume[12] | pret(4) | pas(2)
 * 5 + 32 * 22 = 709 octeti din cei 1024 disponibili pe ATmega328P.
 */
#define EE_MAGIC0   0x43   // 'C'
#define EE_MAGIC1   0x4D   // 'M'
#define EE_MAGIC2   0x39   // '9'
#define EE_VERSION  1
#define EE_HEADER   5
#define EE_ITEM     22
#define EE_MAX      32
#define EE_NAME     12
#define EE_OFF_ID     0
#define EE_OFF_STORE  1
#define EE_OFF_UNIT   2
#define EE_OFF_ACTIVE 3
#define EE_OFF_NAME   4
#define EE_OFF_PRICE 16
#define EE_OFF_STEP  20

uint8_t itemCount = 0;   // nr. produse din EEPROM (cache in RAM)

static uint16_t itemAddr(uint8_t i) { return (uint16_t)EE_HEADER + (uint16_t)i * EE_ITEM; }

// Citire/scriere octet cu octet -> nu depindem de alinierea pe 2/4 octeti.
static uint8_t eeR(uint16_t a)       { return eeprom_read_byte((const uint8_t*)a); }
static void    eeW(uint16_t a, uint8_t v) { eeprom_update_byte((uint8_t*)a, v); }
static uint16_t eeR16(uint16_t a)    { return (uint16_t)eeR(a) | ((uint16_t)eeR(a + 1) << 8); }
static void eeW16(uint16_t a, uint16_t v) {
  eeW(a, (uint8_t)(v & 0xFF)); eeW(a + 1, (uint8_t)(v >> 8));
}
static uint32_t eeR32(uint16_t a) {
  return (uint32_t)eeR(a) | ((uint32_t)eeR(a + 1) << 8) |
         ((uint32_t)eeR(a + 2) << 16) | ((uint32_t)eeR(a + 3) << 24);
}
static void eeW32(uint16_t a, uint32_t v) {
  eeW(a,     (uint8_t)(v & 0xFF));
  eeW(a + 1, (uint8_t)((v >> 8)  & 0xFF));
  eeW(a + 2, (uint8_t)((v >> 16) & 0xFF));
  eeW(a + 3, (uint8_t)((v >> 24) & 0xFF));
}

static void writeItem(uint8_t slot, uint8_t id, uint8_t store, uint8_t unit,
                      const char* name, uint32_t price, uint16_t step) {
  uint16_t a = itemAddr(slot);
  eeW(a + EE_OFF_ID, id);
  eeW(a + EE_OFF_STORE, store);
  eeW(a + EE_OFF_UNIT, unit);
  eeW(a + EE_OFF_ACTIVE, 1);
  for (uint8_t n = 0; n < EE_NAME; n++) eeW(a + EE_OFF_NAME + n, (uint8_t)name[n]);
  eeW32(a + EE_OFF_PRICE, price);
  eeW16(a + EE_OFF_STEP, step);
}

static void catalogReset() {
  eeW(0, EE_MAGIC0); eeW(1, EE_MAGIC1); eeW(2, EE_MAGIC2);
  eeW(3, EE_VERSION); eeW(4, PRODUCT_COUNT);
  for (uint8_t i = 0; i < PRODUCT_COUNT; i++) {
    char nm[13];
    uint8_t n = 0;
    for (; n < EE_NAME; n++) {
      char c = pgm_read_byte(&PRODUCTS[i].name[n]);
      nm[n] = c;
      if (!c) break;
    }
    while (n < sizeof(nm)) nm[n++] = 0;
    writeItem(i, pgm_read_byte(&PRODUCTS[i].id),
              pgm_read_byte(&PRODUCTS[i].storeId),
              pgm_read_byte(&PRODUCTS[i].unit), nm,
              pgm_read_dword(&PRODUCTS[i].priceCents),
              pgm_read_word(&PRODUCTS[i].stepMinor));
  }
  itemCount = PRODUCT_COUNT;
}

static void catalogLoad() {
  if (eeR(0) != EE_MAGIC0 || eeR(1) != EE_MAGIC1 || eeR(2) != EE_MAGIC2 ||
      eeR(3) != EE_VERSION) {
    catalogReset();          // prima pornire: copiem valorile din fabrica
    return;
  }
  itemCount = eeR(4);
  if (itemCount > EE_MAX) catalogReset();   // EEPROM corupt
}

/* ---------------- Citirea produsului curent ---------------- */
static uint8_t  prodId(uint8_t i)       { return eeR(itemAddr(i) + EE_OFF_ID); }
static uint8_t  prodStore(uint8_t i)    { return eeR(itemAddr(i) + EE_OFF_STORE); }
static uint8_t  prodUnit(uint8_t i)     { return eeR(itemAddr(i) + EE_OFF_UNIT); }
static uint32_t prodPrice(uint8_t i)    { return eeR32(itemAddr(i) + EE_OFF_PRICE); }
static uint16_t prodStep(uint8_t i)     { return eeR16(itemAddr(i) + EE_OFF_STEP); }
static uint8_t  prodActive(uint8_t i)   { return eeR(itemAddr(i) + EE_OFF_ACTIVE); }
static uint8_t  prodDecimals(uint8_t i) { return pgm_read_byte(&UNITS[prodUnit(i)].decimals); }

static void prodName(uint8_t i, char* dst, uint8_t max) {
  if (!max) return;
  uint16_t a = itemAddr(i) + EE_OFF_NAME;
  uint8_t n = 0;
  for (; n < (uint8_t)(max - 1) && n < EE_NAME; n++) {
    char c = eeR(a + n);
    if (!c) break;
    dst[n] = c;
  }
  dst[n] = 0;
}

static void unitLabel(uint8_t u, char* dst) {
  uint8_t n = 0;
  for (; n < 3; n++) {
    char c = pgm_read_byte(&UNITS[u].label[n]);
    if (!c) break;
    dst[n] = c;
  }
  dst[n] = 0;
}

/* ---------------- Stare ---------------- */
uint8_t  currentStore = 1;
uint8_t  selectedPos  = 0;
uint32_t qtyMinor     = 0;   // mereu intreg, in unitati minore (uint32: 100 kg = 100000 g)
uint8_t  mode         = 0;   // 0 = lista, 1 = cantitate, 2 = bon inchis

struct Line {
  uint8_t  id;
  uint32_t qty;
  uint32_t price;
  uint8_t  unit;
  uint16_t step;
};
Line    cart[12];
uint8_t cartCount = 0;
uint32_t lastTotal = 0;

static uint8_t filteredCount() {
  uint8_t n = 0;
  for (uint8_t i = 0; i < itemCount; i++)
    if (prodStore(i) == currentStore && prodActive(i)) n++;
  return n;
}

static uint8_t productAt(uint8_t pos) {
  uint8_t seen = 0;
  for (uint8_t i = 0; i < itemCount; i++) {
    if (prodStore(i) != currentStore || !prodActive(i)) continue;
    if (seen == pos) return i;
    seen++;
  }
  return 0xFF;
}

static uint8_t findPosById(uint8_t id) {
  uint8_t n = filteredCount();
  for (uint8_t p = 0; p < n; p++) {
    uint8_t i = productAt(p);
    if (prodId(i) == id) return p;
  }
  return 0xFF;
}

static uint16_t currentStep() {
  uint8_t i = productAt(selectedPos);
  if (i == 0xFF) return 1;
  uint16_t s = prodStep(i);
  return s ? s : pgm_read_word(&UNITS[prodUnit(i)].stepMinor);
}

static uint32_t totalFor(uint32_t price, uint32_t qty, uint8_t unit) {
  uint32_t denom = 1;
  for (uint8_t d = pgm_read_byte(&UNITS[unit].decimals); d > 0; d--) denom *= 10;
  return ((price * qty) + denom / 2) / denom;   // rotunjire la cent
}

static uint32_t lineTotal() {
  uint8_t i = productAt(selectedPos);
  if (i == 0xFF || !qtyMinor) return 0;
  return totalFor(prodPrice(i), qtyMinor, prodUnit(i));
}

static uint32_t cartTotal() {
  uint32_t t = 0;
  for (uint8_t c = 0; c < cartCount; c++)
    t += totalFor(cart[c].price, cart[c].qty, cart[c].unit);
  return t;
}

/* ---------------- Formatare fara float ---------------- */
static void formatFixed(char* buf, uint32_t value, uint8_t dec) {
  uint32_t scale = 1;
  for (uint8_t i = 0; i < dec; i++) scale *= 10;
  uint8_t p = 0;
  uint32_t whole = value / scale;
  char tmp[12];
  uint8_t n = 0;
  if (!whole) tmp[n++] = '0';
  while (whole) { tmp[n++] = '0' + (whole % 10); whole /= 10; }
  while (n) buf[p++] = tmp[--n];
  if (dec) {
    buf[p++] = '.';
    uint32_t frac = value % scale, lead = scale / 10;
    while (lead) { buf[p++] = '0' + frac / lead; frac %= lead; lead /= 10; }
  }
  buf[p] = 0;
}

static void formatMoney(char* buf, uint32_t cents) { formatFixed(buf, cents, 2); }

static uint8_t putNum(char* b, uint8_t v) {
  char t[4];
  uint8_t n = 0;
  if (!v) t[n++] = '0';
  while (v) { t[n++] = '0' + (v % 10); v /= 10; }
  uint8_t p = 0;
  while (n) b[p++] = t[--n];
  return p;
}

/* ---------------- LCD ---------------- */
static void lcdLine(uint8_t row, const char* a, const char* b) {
  lcd.setCursor(0, row);
  uint8_t col = 0;
  for (const char* s = a; *s && col < 16; ++s, ++col) lcd.print(*s);
  for (const char* s = b; *s && col < 16; ++s, ++col) lcd.print(*s);
  while (col < 16) { lcd.print(' '); ++col; }
}

static void render() {
  char a[40], b[40], name[13], unit[4], tmp[16];

  if (mode == 2) {
    formatMoney(tmp, lastTotal);
    strcpy(a, "TOTAL ");
    strcat(a, tmp);
    strcat(a, " RON");
    lcdLine(0, a, "");
    lcdLine(1, "Bon incheiat", "");
    return;
  }

  uint8_t idx = productAt(selectedPos);
  if (idx == 0xFF) {
    lcdLine(0, "Magazin gol", "");
    lcdLine(1, "STORE:<id>", "");
    return;
  }

  prodName(idx, name, sizeof(name));
  unitLabel(prodUnit(idx), unit);

  if (mode == 0) {
    uint8_t n = filteredCount();
    uint8_t p = putNum(a, (uint8_t)(selectedPos + 1));
    a[p++] = '/';
    p += putNum(a + p, n);
    a[p++] = ' ';
    strcpy(a + p, name);

    formatMoney(tmp, prodPrice(idx));
    strcpy(b, ">");
    strcat(b, tmp);
    strcat(b, "/");
    strcat(b, unit);
    lcdLine(0, a, "");
    lcdLine(1, b, "");
  } else {
    formatFixed(tmp, qtyMinor, prodDecimals(idx));
    strcpy(a, name);
    strcat(a, " ");
    strcat(a, tmp);
    strcat(a, " ");
    strcat(a, unit);

    formatMoney(tmp, lineTotal());
    strcpy(b, "= ");
    strcat(b, tmp);
    strcat(b, " RON");
    lcdLine(0, a, "");
    lcdLine(1, b, "");
  }
}

/* ---------------- Raspunsuri serial ---------------- */
static void sendState() {
  Serial.print("STATE|");
  Serial.print(currentStore);
  Serial.print('|');
  uint8_t idx = productAt(selectedPos);
  Serial.print(idx == 0xFF ? 0 : prodId(idx));
  Serial.print('|');
  Serial.print(qtyMinor);
  Serial.print('|');
  Serial.print(mode);
  Serial.print('|');
  Serial.print(cartCount);
  Serial.print('|');
  Serial.print(cartTotal());
  Serial.print('|');
  Serial.print(lineTotal());
  Serial.print('|');
  Serial.println(lastTotal);   // ultimul bon inchis (detectare notificare in GUI)
}

static void sendList() {
  Serial.print("LIST|");
  Serial.println(currentStore);     // GUI-ul verifica intotdeauna magazinul listei
  uint8_t n = filteredCount();
  for (uint8_t p = 0; p < n; p++) {
    uint8_t i = productAt(p);
    char name[13], unit[4];
    prodName(i, name, sizeof(name));
    unitLabel(prodUnit(i), unit);
    Serial.print("ITEM|");
    Serial.print(prodId(i));
    Serial.print('|');
    Serial.print(name);
    Serial.print('|');
    Serial.print(unit);
    Serial.print('|');
    Serial.print(prodPrice(i));
    Serial.print('|');
    // trimitem pasul EFECTIV (daca produsul nu are override, cel al unitatii)
    uint16_t step = prodStep(i);
    if (!step) step = pgm_read_word(&UNITS[prodUnit(i)].stepMinor);
    Serial.print(step);
    Serial.print('|');
    Serial.println(prodDecimals(i));
  }
  Serial.println("END");
}

static void sendCart() {
  for (uint8_t c = 0; c < cartCount; c++) {
    char unit[4];
    unitLabel(cart[c].unit, unit);
    Serial.print("LINE|");
    Serial.print(cart[c].id);
    Serial.print('|');
    Serial.print(cart[c].qty);
    Serial.print('|');
    Serial.print(unit);
    Serial.print('|');
    Serial.print(cart[c].price);
    Serial.print('|');
    Serial.print(totalFor(cart[c].price, cart[c].qty, cart[c].unit));
    Serial.print('|');
    Serial.println(pgm_read_byte(&UNITS[cart[c].unit].decimals));  // formatare corecta chiar si cu cache gol
  }
  Serial.print("CART_TOTAL|");
  Serial.println(cartTotal());
  Serial.println("END");
}

static void sendOk(const char* extra) {
  if (extra) { Serial.print("OK|"); Serial.println(extra); }
  else Serial.println("OK");
}
static void sendErr(const char* code) {
  Serial.print("ERR:");
  Serial.println(code);
}

/* ---------------- Editarea catalogului (EEPROM) ---------------- */
static bool idExists(uint8_t id) {
  for (uint8_t i = 0; i < itemCount; i++)
    if (prodId(i) == id) return true;
  return false;
}

// LCD-ul stie doar ASCII; inlocuim diacriticele si '|' cu spatiu.
static void cleanName(char* dst, const char* src) {
  uint8_t n = 0;
  for (; src[n] && n < EE_NAME; n++) {
    uint8_t c = (uint8_t)src[n];
    dst[n] = (c >= 32 && c <= 126 && c != '|') ? (char)c : ' ';
  }
  while (n && dst[n - 1] == ' ') n--;
  dst[n] = 0;
}

static void normalizeSelection() {
  uint8_t n = filteredCount();
  if (!n || selectedPos >= n) { selectedPos = 0; qtyMinor = 0; mode = 0; }
  // Liniile al caror produs a fost sters nu mai pot fi afisate corect.
  uint8_t w = 0;
  for (uint8_t c = 0; c < cartCount; c++)
    if (idExists(cart[c].id)) cart[w++] = cart[c];
  cartCount = w;
  render();
}

// Imparte "1|Lapte|2|550|0" in campuri (modifica bufferul primit).
static uint8_t splitFields(char* s, char* f[], uint8_t max) {
  uint8_t n = 0;
  if (!s) return 0;
  f[n++] = s;
  for (; *s && n < max; s++)
    if (*s == '|') { *s = 0; f[n++] = s + 1; }
  return n;
}

// Accepta atat eticheta ("buc", "kg", "L") cat si indexul (0, 1, 2).
static uint8_t parseUnit(const char* s) {
  if (!strcmp(s, "buc")) return 0;
  if (!strcmp(s, "kg"))  return 1;
  if (!strcmp(s, "L"))   return 2;
  if (s[0] >= '0' && s[0] <= '2' && !s[1]) return (uint8_t)(s[0] - '0');
  return 0xFF;
}

static bool parseItemFields(char* f[], uint8_t n, uint8_t first,
                            uint8_t& store, char* name, uint8_t& unit,
                            uint32_t& price, uint16_t& step) {
  if (n < first + 5) return false;
  store = (uint8_t)atoi(f[first]);
  cleanName(name, f[first + 1]);
  if (!name[0]) return false;
  unit = parseUnit(f[first + 2]);
  long p = atol(f[first + 3]);
  long s = atol(f[first + 4]);
  if (store < 1 || store > 3 || unit > 2) return false;
  if (p < 0 || p > 1000000L) return false;    // max 10.000,00 RON / unitate
  if (s < 0 || s > 100000L) return false;     // 0 = foloseste pasul unitatii
  price = (uint32_t)p;
  step = (uint16_t)s;
  return true;
}

static char lowerAscii(char c) {
  return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
}

static bool containsCI(const char* hay, const char* needle) {
  if (!needle || !*needle) return true;
  for (const char* h = hay; *h; h++) {
    const char* a = h;
    const char* b = needle;
    while (*a && *b && lowerAscii(*a) == lowerAscii(*b)) { a++; b++; }
    if (!*b) return true;
  }
  return false;
}

// CAT|id|store|nume|unitate|pret|pas|dec  (pentru editor si pentru cautare)
static void catalogSendAll(const char* needle) {
  for (uint8_t i = 0; i < itemCount; i++) {
    char name[13], unit[4];
    prodName(i, name, sizeof(name));
    if (!containsCI(name, needle)) continue;
    unitLabel(prodUnit(i), unit);
    Serial.print("CAT|");
    Serial.print(prodId(i));    Serial.print('|');
    Serial.print(prodStore(i)); Serial.print('|');
    Serial.print(name); Serial.print('|');
    Serial.print(unit); Serial.print('|');
    Serial.print(prodPrice(i)); Serial.print('|');
    uint16_t step = prodStep(i);
    if (!step) step = pgm_read_word(&UNITS[prodUnit(i)].stepMinor);
    Serial.print(step); Serial.print('|');
    Serial.println(prodDecimals(i));
  }
  Serial.println("END");
}

static void catalogAdd(char* args) {
  char* f[6];
  uint8_t n = splitFields(args, f, 6);
  uint8_t store, unit;
  char name[13];
  uint32_t price;
  uint16_t step;
  if (!parseItemFields(f, n, 0, store, name, unit, price, step)) { sendErr("FIELDS"); return; }
  if (itemCount >= EE_MAX) { sendErr("FULL"); return; }
  uint8_t maxId = 0;
  for (uint8_t i = 0; i < itemCount; i++) if (prodId(i) > maxId) maxId = prodId(i);
  if (maxId >= 250) { sendErr("FULL"); return; }
  writeItem(itemCount, (uint8_t)(maxId + 1), store, unit, name, price, step);
  itemCount++;
  eeW(4, itemCount);
  normalizeSelection();
  sendOk("ITEMADD");
}

static void catalogEdit(char* args) {
  char* f[7];
  uint8_t n = splitFields(args, f, 7);
  if (n < 6) { sendErr("FIELDS"); return; }
  uint8_t id = (uint8_t)atoi(f[0]);
  uint8_t slot = 0xFF;
  for (uint8_t i = 0; i < itemCount; i++) if (prodId(i) == id) { slot = i; break; }
  if (slot == 0xFF) { sendErr("NOTFOUND"); return; }

  uint8_t store, unit;
  char name[13];
  uint32_t price;
  uint16_t step;
  if (!parseItemFields(f, n, 1, store, name, unit, price, step)) { sendErr("FIELDS"); return; }
  writeItem(slot, id, store, unit, name, price, step);
  qtyMinor = 0;
  mode = 0;
  normalizeSelection();
  sendOk("ITEMEDIT");
}

static void catalogDelete(char* args) {
  uint8_t id = (uint8_t)atoi(args);
  uint8_t slot = 0xFF;
  for (uint8_t i = 0; i < itemCount; i++) if (prodId(i) == id) { slot = i; break; }
  if (slot == 0xFF) { sendErr("NOTFOUND"); return; }

  for (uint8_t i = slot; i + 1 < itemCount; i++) {
    uint16_t src = itemAddr(i + 1), dst = itemAddr(i);
    for (uint8_t b = 0; b < EE_ITEM; b++) eeW(dst + b, eeR(src + b));
  }
  uint16_t last = itemAddr(itemCount - 1);
  for (uint8_t b = 0; b < EE_ITEM; b++) eeW(last + b, 0);
  itemCount--;
  eeW(4, itemCount);
  normalizeSelection();
  sendOk("ITEMDEL");
}

static void catalogRestore() {
  catalogReset();
  selectedPos = 0;
  qtyMinor = 0;
  mode = 0;
  normalizeSelection();
  sendOk("RESET");
}

/* ---------------- Actiuni ---------------- */
static void setQty(uint32_t q) {
  uint16_t s = currentStep();
  if (s > 1) q = (q / s) * s;               // aliniere la pas
  if (q > QTY_MAX) q = QTY_MAX;
  qtyMinor = q;
  mode = q ? 1 : 0;
  render();
  sendOk("QTY");
}

static void addLine() {
  uint8_t idx = productAt(selectedPos);
  if (idx == 0xFF) { sendErr("PHANTOM"); return; }
  if (!qtyMinor)   { sendErr("QTY0"); return; }
  if (cartCount >= 12) { sendErr("FULL"); return; }
  cart[cartCount].id    = prodId(idx);
  cart[cartCount].qty   = qtyMinor;
  cart[cartCount].price = prodPrice(idx);
  cart[cartCount].unit  = prodUnit(idx);
  cart[cartCount].step  = currentStep();
  cartCount++;
  qtyMinor = 0;
  mode = 0;
  render();
  sendOk("ADD");
}

static void closeSale() {
  lastTotal = cartTotal();
  cartCount = 0;
  mode = 2;
  render();
  Serial.print("CLOSED|");
  Serial.println(lastTotal);
}

static void selectById(uint8_t id) {
  uint8_t p = findPosById(id);
  if (p == 0xFF) { sendErr("PHANTOM"); return; }
  selectedPos = p;
  qtyMinor = 0;
  mode = 0;
  render();
  sendOk("SEL");
}

static void setStore(uint8_t s) {
  if (s < 1 || s > 3) { sendErr("STORE"); return; }
  currentStore = s;
  selectedPos = 0;
  qtyMinor = 0;
  mode = 0;
  render();
  sendOk("STORE");
}

/* ---------------- Evenimente (butoane + serial) ---------------- */
enum { EV_NONE = 0, EV_RIGHT = 1, EV_UP = 2, EV_DOWN = 3,
       EV_LEFT = 4, EV_SELECT = 5, EV_LONG = 6 };

static void applyEvent(uint8_t ev) {
  uint8_t n = filteredCount();

  if (mode == 2) {              // orice tasta dupa bon -> lista
    mode = 0;
    qtyMinor = 0;
    render();
    return;
  }
  if (!n) return;

  uint16_t step = currentStep();
  switch (ev) {
    case EV_RIGHT:
      selectedPos = (selectedPos + 1) % n;
      qtyMinor = 0;
      break;
    case EV_LEFT:
      selectedPos = (selectedPos + n - 1) % n;
      qtyMinor = 0;
      break;
    case EV_UP:
      if (qtyMinor <= QTY_MAX - step) qtyMinor += step;
      else qtyMinor = QTY_MAX;
      break;
    case EV_DOWN:
      qtyMinor = (qtyMinor >= step) ? (qtyMinor - step) : 0;
      break;
    case EV_SELECT:
      if (qtyMinor) { addLine(); return; }
      mode = 1;              // intra in ecranul de cantitate, chiar si de la 0
      render();
      return;
    case EV_LONG:
      closeSale();
      return;
    default:
      return;
  }
  mode = qtyMinor ? 1 : 0;
  render();
}

/* ---------------- Butoane ---------------- */
static uint8_t rawKey() {
  int v = analogRead(A0);
  if (v < 50) return EV_RIGHT;
  if (v < 240) return EV_UP;
  if (v < 360) return EV_DOWN;
  if (v < 500) return EV_LEFT;
  if (v >= 650 && v < 900) return EV_SELECT;
  return EV_NONE;
}

uint8_t lastKey = EV_NONE, fired = 0, longFired = 0;
unsigned long keyStart = 0;

static void handleButtons() {
  uint8_t k = rawKey();
  unsigned long now = millis();

  if (k != lastKey) {
    lastKey = k;
    keyStart = now;
    fired = 0;
    longFired = 0;
    return;
  }
  if (k == EV_NONE) return;

  if (!fired && now - keyStart >= 40) {
    fired = 1;
    applyEvent(k);
  }
  if (k == EV_SELECT && fired && !longFired && now - keyStart >= 800) {
    longFired = 1;
    applyEvent(EV_LONG);
  }
}

/* ---------------- Protocol ---------------- */
static void handleCommand(char* cmd) {
  if (!strcmp(cmd, "PING"))   { Serial.println("PONG"); return; }
  if (!strcmp(cmd, "STATE?")) { sendState(); return; }
  if (!strcmp(cmd, "LIST?"))  { sendList(); return; }
  if (!strcmp(cmd, "CART?"))  { sendCart(); return; }
  if (!strcmp(cmd, "RAW?"))   { Serial.print("RAW:"); Serial.println(analogRead(A0)); return; }
  if (!strcmp(cmd, "CATALOG?"))     { catalogSendAll(NULL); return; }
  if (!strncmp(cmd, "FIND:", 5))    { catalogSendAll(cmd + 5); return; }
  if (!strncmp(cmd, "ITEMADD:", 8)) { catalogAdd(cmd + 8); return; }
  if (!strncmp(cmd, "ITEMEDIT:", 9)){ catalogEdit(cmd + 9); return; }
  if (!strncmp(cmd, "ITEMDEL:", 8)) { catalogDelete(cmd + 8); return; }
  if (!strcmp(cmd, "CATALOG_RESET")){ catalogRestore(); return; }

  if (!strncmp(cmd, "STORE:", 6)) { setStore((uint8_t)atoi(cmd + 6)); return; }
  if (!strncmp(cmd, "SEL:", 4))   { selectById((uint8_t)atoi(cmd + 4)); return; }
  if (!strncmp(cmd, "QTY:", 4))   { setQty((uint32_t)atol(cmd + 4)); return; }

  if (!strcmp(cmd, "INC"))   { applyEvent(EV_UP); return; }
  if (!strcmp(cmd, "DEC"))   { applyEvent(EV_DOWN); return; }
  if (!strcmp(cmd, "NEXT"))  { applyEvent(EV_RIGHT); return; }
  if (!strcmp(cmd, "PREV"))  { applyEvent(EV_LEFT); return; }
  if (!strcmp(cmd, "ADD"))   { addLine(); return; }
  if (!strcmp(cmd, "CLOSE")) { closeSale(); return; }

  sendErr("CMD");
}

char cmdBuf[64];
uint8_t cmdLen = 0;

void setup() {
  Serial.begin(115200);
  lcd.begin(16, 2);
  catalogLoad();          // citeste catalogul din EEPROM (sau il initializeaza)
  render();
  Serial.println("READY|Casa de marcat v2 (catalog editabil)");
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (cmdLen) {
        cmdBuf[cmdLen] = 0;
        handleCommand(cmdBuf);
        cmdLen = 0;
      }
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = c;
    }
  }
  handleButtons();
}
