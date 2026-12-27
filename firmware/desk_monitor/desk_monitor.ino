// Desk Monitor: shows images (128x64, 1 bit) sent by the PC over USB or Wi-Fi.
// No extra libraries needed, only the "esp32" board package by Espressif.
//
//   OLED   ESP32
//   GND -> GND
//   VCC -> 3V3   (not 5V)
//   SCL -> GPIO 22
//   SDA -> GPIO 21

#include <DNSServer.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <Wire.h>
#include "schrift.h"

// ---------- Settings ----------
#if CONFIG_IDF_TARGET_ESP32
const int PIN_SDA = 21, PIN_SCL = 22;
#else  // ESP32-C3 / -S3
const int PIN_SDA = 8, PIN_SCL = 9;
#endif
const int SPALTEN_VERSATZ = 0;  // 0 = SSD1306 (0.96"), 2 = SH1106 (mostly 1.3")
const char *NAME = "desk-monitor";  // on your network: http://desk-monitor.local
// -----------------------------------

const size_t BILD = 1024;
const uint32_t FUNKSTILLE = 30000;  // after this the PC counts as gone

uint8_t oled = 0x3C;
uint8_t bild[BILD], puffer[BILD];
uint32_t letztesBild = 0, bilder = 0;
bool pcDa = false;

Preferences speicher;
WebServer server(80);
DNSServer dns;
String ssid, passwort, apPasswort;
bool portal = false, verbunden = false;
uint32_t wlanStart = 0;

// ---------- Display ----------
void befehl(std::initializer_list<uint8_t> b) {
  Wire.beginTransmission(oled);
  Wire.write(0x00);
  for (uint8_t x : b) Wire.write(x);
  Wire.endTransmission();
}

void zeigen(const uint8_t *b) {
  for (int seite = 0; seite < 8; seite++) {
    befehl({(uint8_t)(0xB0 | seite), (uint8_t)(SPALTEN_VERSATZ & 0x0F), (uint8_t)(0x10 | (SPALTEN_VERSATZ >> 4))});
    for (int x = 0; x < 128; x += 32) {
      Wire.beginTransmission(oled);
      Wire.write(0x40);
      Wire.write(b + seite * 128 + x, 32);
      Wire.endTransmission();
    }
  }
}

void displayStart() {
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(400000);
  Wire.beginTransmission(0x3C);
  if (Wire.endTransmission() != 0) {
    Wire.beginTransmission(0x3D);
    if (Wire.endTransmission() == 0) oled = 0x3D;
    else Serial.println("OLED not found - check SDA/SCL wires");
  }
  befehl({0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0x8D, 0x14, 0x20, 0x02,
          0xA1, 0xC8, 0xDA, 0x12, 0x81, 0x8F, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6});
  memset(bild, 0, BILD);
  zeigen(bild);
  befehl({0xAF});
}

// Own messages, only while the PC sends nothing (8 lines, 21 characters)
void zeile(int seite, const String &t) {
  int x = 0;
  for (size_t i = 0; i < t.length() && x + 6 <= 128; i++, x += 6) {
    uint8_t c = t[i];
    if (c < 32 || c > 126) c = '?';
    memcpy_P(bild + seite * 128 + x, SCHRIFT[c - 32], 5);
  }
}

void meldung() {
  memset(bild, 0, BILD);
  zeile(0, "DESK MONITOR");
  if (portal) {
    zeile(2, "Wi-Fi setup:");
    zeile(3, String("Net: ") + NAME);
    zeile(4, "Password: " + apPasswort);
    zeile(5, "then 192.168.4.1");
    zeile(7, "or use USB on a PC");
  } else if (verbunden) {
    zeile(2, "Waiting for the PC");
    zeile(4, String(NAME) + ".local");
    zeile(5, WiFi.localIP().toString());
  } else {
    zeile(2, "Connecting to Wi-Fi");
    zeile(3, ssid);
  }
  zeigen(bild);
}

void neuesBild(const uint8_t *b) {
  memcpy(bild, b, BILD);
  zeigen(bild);
  letztesBild = millis();
  pcDa = true;
  bilder++;
}

// ---------- USB: "CMF1" + 1024 bytes + checksum (2 bytes, low first) ----------
void usbLesen() {
  static size_t n = 0;
  static uint8_t kopf = 0, summe[2];
  static uint32_t zuletzt = 0;
  const char *KENNUNG = "CMF1";
  if (n || kopf) {
    if (millis() - zuletzt > 500) n = kopf = 0;  // broken transfer
  }
  while (Serial.available()) {
    uint8_t c = Serial.read();
    zuletzt = millis();
    if (kopf < 4) {
      if (c == KENNUNG[kopf]) kopf++;
      else kopf = (c == 'C') ? 1 : 0;
      if (kopf == 4) n = 0;
      continue;
    }
    if (n < BILD) puffer[n] = c;
    else summe[n - BILD] = c;
    if (++n == BILD + 2) {
      uint16_t s = 0;
      for (size_t i = 0; i < BILD; i++) s += puffer[i];
      bool ok = s == (summe[0] | (summe[1] << 8));
      if (ok) neuesBild(puffer);
      Serial.println(ok ? "CM-OK" : "CM-ERROR");
      n = kopf = 0;
    }
  }
}

// ---------- Wi-Fi ----------
String html(String s) {
  s.replace("&", "&amp;");
  s.replace("<", "&lt;");
  s.replace(">", "&gt;");
  s.replace("\"", "&quot;");
  return s;
}

void startseite() {
  if (!portal) {
    server.send(200, "text/plain; charset=utf-8", "Desk Monitor is running. Images received: " + String(bilder));
    return;
  }
  server.send(200, "text/html; charset=utf-8",
    "<!doctype html><meta name=viewport content='width=device-width'><title>Desk Monitor</title>"
    "<style>body{font:18px sans-serif;max-width:22em;margin:2em auto;padding:0 1em}"
    "input,button{font:inherit;width:100%;box-sizing:border-box;padding:.6em;margin:.3em 0 1em}</style>"
    "<h1>Desk Monitor</h1><form method=post action=/wlan>"
    "<label>Wi-Fi name (2.4 GHz)<input name=s required maxlength=32 value=\"" + html(ssid) + "\"></label>"
    "<label>Wi-Fi password<input name=p type=password maxlength=63></label><button>Connect</button></form>");
}

void wlanSpeichern() {
  if (!portal) { server.send(403, "text/plain", "Setup mode only"); return; }
  speicher.putString("ssid", server.arg("s"));
  speicher.putString("pass", server.arg("p"));
  server.send(200, "text/html; charset=utf-8", "<meta charset=utf-8>Saved. The monitor restarts and connects.");
  delay(1000);
  ESP.restart();
}

size_t rohLaenge = 0;
void bildEmpfangen() {
  HTTPRaw &r = server.raw();
  if (r.status == RAW_START) rohLaenge = 0;
  else if (r.status == RAW_WRITE) {
    if (rohLaenge + r.currentSize <= BILD) memcpy(puffer + rohLaenge, r.buf, r.currentSize);
    rohLaenge += r.currentSize;
  }
}
void bildFertig() {
  bool ok = rohLaenge == BILD;
  rohLaenge = 0;
  if (ok) neuesBild(puffer);
  server.send(ok ? 200 : 400, "text/plain", ok ? "CM-OK" : "1024 bytes expected");
}

void portalStart() {
  portal = true;
  apPasswort = String(10000000UL + esp_random() % 90000000UL);
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAP(NAME, apPasswort);
  dns.start(53, "*", WiFi.softAPIP());
  if (!pcDa) meldung();
}

void wlanPflegen() {
  bool jetzt = WiFi.status() == WL_CONNECTED;
  if (jetzt != verbunden) {
    verbunden = jetzt;
    wlanStart = millis();
    if (jetzt) {
      if (portal) { dns.stop(); WiFi.softAPdisconnect(true); WiFi.mode(WIFI_STA); portal = false; }
      MDNS.end();
      if (MDNS.begin(NAME)) MDNS.addService("http", "tcp", 80);
      Serial.println("Wi-Fi connected: " + WiFi.localIP().toString());
    }
    if (!pcDa) meldung();
  }
  if (verbunden) return;
  if (!portal && (ssid.isEmpty() || millis() - wlanStart > 30000)) {
    portalStart();
    wlanStart = millis();
  } else if (portal && !ssid.isEmpty() && WiFi.softAPgetStationNum() == 0 && millis() - wlanStart > 60000) {
    WiFi.begin(ssid.c_str(), passwort.c_str());  // e.g. the router was off for a moment
    wlanStart = millis();
  }
}

void setup() {
  Serial.setRxBufferSize(2048);
  Serial.begin(115200);
  displayStart();
  speicher.begin("monitor", false);
  ssid = speicher.getString("ssid", "");
  passwort = speicher.getString("pass", "");
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(NAME);
  if (!ssid.isEmpty()) WiFi.begin(ssid.c_str(), passwort.c_str());
  wlanStart = millis();
  server.on("/", HTTP_GET, startseite);
  server.on("/wlan", HTTP_POST, wlanSpeichern);
  server.on("/frame", HTTP_POST, bildFertig, bildEmpfangen);
  server.onNotFound([] {
    if (portal) { server.sendHeader("Location", "http://192.168.4.1/"); server.send(302); }
    else server.send(404, "text/plain", "Not found");
  });
  server.begin();
  meldung();
}

void loop() {
  usbLesen();
  wlanPflegen();
  if (portal) dns.processNextRequest();
  server.handleClient();
  if (pcDa && millis() - letztesBild > FUNKSTILLE) {
    pcDa = false;
    meldung();
  }
  delay(2);
}
