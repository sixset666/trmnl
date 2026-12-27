/*
 * TRMNL 7.5" 3-Color E-Ink (FW 1.2.1) — тонкий клиент для
 * Waveshare e-Paper ESP32 Driver Board Rev 3 + HINK-E075A07-A0 (880x528, Ч/Б/Красный, SSD1677).
 *
 * Формат /api/device/frame.bin:
 *   - 2-слойный 3-color (116 160 байт): [BW_plane 58 080 B][RED_plane 58 080 B]
 *   - Совместимость с 1-слойным ч/б (58 080 B): только [BW_plane]
 *   Сервер уже инвертирует биты (1 = чернила, 0 = белый) под GxEPD2::drawBitmap().
 */

#include <Arduino.h>
#include <SPI.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <Preferences.h>
#include <ArduinoJson.h>
#include <GxEPD2_BW.h>
#include <GxEPD2_3C.h>

#include "config.h"

#if OTA_ENABLED
  #include <ArduinoOTA.h>
#endif

// На случай сборки со старым config.h без PLANE_BYTES
#ifndef PLANE_BYTES
  #define PLANE_BYTES ((SCREEN_WIDTH * SCREEN_HEIGHT) / 8)
#endif

// Разбиваем каждый слой (58 080 Б) на 8 полос по 7 260 Б, чтобы DRAM ESP32 не требовала
// два смежных блока по 58 КБ (иначе красный слой может не выделиться при фрагментации кучи).
#define STRIP_COUNT 8
#define STRIP_ROWS  (SCREEN_HEIGHT / STRIP_COUNT)
#define STRIP_BYTES (PLANE_BYTES / STRIP_COUNT)
static_assert(SCREEN_HEIGHT % STRIP_COUNT == 0, "SCREEN_HEIGHT must be divisible by STRIP_COUNT");
static_assert(PLANE_BYTES % STRIP_COUNT == 0, "PLANE_BYTES must be divisible by STRIP_COUNT");

// Выбор драйвера 7.5" дисплея
#if defined(PANEL_HINK_E075A07)
  // HINK-E075A07-A0 / GDEH075Z90 (880x528, Ч/Б/Красный, SSD1677)
  GxEPD2_3C<GxEPD2_750c_Z90, GxEPD2_750c_Z90::HEIGHT / 8> display(
      GxEPD2_750c_Z90(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
  #define PANEL_IS_3COLOR 1
#elif defined(PANEL_GDEY075T7)
  GxEPD2_BW<GxEPD2_750_GDEY075T7, GxEPD2_750_GDEY075T7::HEIGHT / 4> display(
      GxEPD2_750_GDEY075T7(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#elif defined(PANEL_WAVESHARE_750_V1)
  GxEPD2_BW<GxEPD2_750, GxEPD2_750::HEIGHT / 4> display(
      GxEPD2_750(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#else
  GxEPD2_BW<GxEPD2_750_T7, GxEPD2_750_T7::HEIGHT / 4> display(
      GxEPD2_750_T7(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#endif

// Выделенная шина HSPI для Waveshare e-Paper ESP32 Driver Board (SCK=13, MOSI=14, CS=15)
static SPIClass epdSpi(HSPI);

// Два слоя в виде массивов из 8 полос в heap (чёрный + красный) для обхода фрагментации RAM
static uint8_t *bwStrips[STRIP_COUNT] = {nullptr};
static uint8_t *redStrips[STRIP_COUNT] = {nullptr};
static bool bwReady = false;
static bool redReady = false;
static bool hasRedPlane = false;

WebServer localServer(DEVICE_HTTP_PORT);
Preferences prefs;

static String activeServerUrl = SERVER_URL;
static String currentHash = "";
static String currentMode = "";
static String pendingRefreshMode = "full";
static bool refreshRequested = false;
static bool otaInProgress = false;
static uint32_t lastPollMs = 0;
static uint32_t lastDiscoveryMs = 0;
static uint32_t pollIntervalMs = POLL_INTERVAL_MS;
static uint16_t partialCount = 0;
static uint16_t failedHeartbeats = 0;

// -------------------- Вспомогательные функции --------------------

void showStatusScreen(const String &title, const String &line1, const String &line2 = "") {
  display.setFullWindow();
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    display.setTextColor(GxEPD_BLACK);
    display.setTextSize(3);
    display.setCursor(40, 120);
    display.print(title);

    display.drawLine(40, 165, display.width() - 40, 165, GxEPD_BLACK);

    display.setTextSize(2);
    display.setCursor(40, 195);
    display.print(line1);
    if (line2.length() > 0) {
      display.setCursor(40, 235);
      display.print(line2);
    }

    display.setTextSize(1);
    display.setCursor(40, display.height() - 36);
    display.print("TRMNL 7.5 E-Ink FW " FW_VERSION " | Server: " + activeServerUrl);
  } while (display.nextPage());
}

void drawFrameBuffer(bool useFullRefresh) {
  if (!bwReady) {
    Serial.println("[EPD] bwStrips не выделены!");
    return;
  }

  const int16_t w = SCREEN_WIDTH;
  const int16_t h = SCREEN_HEIGHT;
  int16_t ox = (display.width() - w) / 2;
  int16_t oy = (display.height() - h) / 2;
  if (ox < 0) ox = 0;
  if (oy < 0) oy = 0;

#if defined(PANEL_IS_3COLOR)
  (void)useFullRefresh;
  display.setFullWindow();
  partialCount = 0;
#else
  if (useFullRefresh || partialCount >= MAX_PARTIAL_BEFORE_FULL) {
    display.setFullWindow();
    partialCount = 0;
  } else {
    display.setPartialWindow(0, 0, display.width(), display.height());
    partialCount++;
  }
#endif

  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    for (uint8_t s = 0; s < STRIP_COUNT; s++) {
      int16_t sy = oy + (int16_t)s * STRIP_ROWS;
      // 1-й слой: чёрные чернила (1=чёрный, 0=прозрачно)
      display.drawBitmap(ox, sy, bwStrips[s], w, STRIP_ROWS, GxEPD_BLACK);
#if defined(PANEL_IS_3COLOR)
      // 2-й слой: красные чернила (1=красный, 0=прозрачно)
      if (hasRedPlane && redReady) {
        display.drawBitmap(ox, sy, redStrips[s], w, STRIP_ROWS, GxEPD_RED);
      }
#endif
    }
  } while (display.nextPage());

#if defined(PANEL_IS_3COLOR)
  // Даём 3-цветному контроллеру SSD1677 спокойно завершить установку пигмента
  uint32_t waitStart = millis();
  while (digitalRead(EPD_BUSY) == HIGH && (millis() - waitStart) < 12000) {
    delay(50);
  }
  display.powerOff();
#endif
}

// -------------------- NVS и UDP-автопоиск сервера --------------------

void loadSavedServerUrl() {
  if (prefs.begin("trmnl", true)) {
    String saved = prefs.getString("server_url", "");
    prefs.end();
    if (saved.startsWith("http://") || saved.startsWith("https://")) {
      activeServerUrl = saved;
      Serial.printf("[NVS] Сохранённый адрес сервера: %s\n", activeServerUrl.c_str());
    }
  }
}

void saveServerUrl(const String &url) {
  if (url.isEmpty() || url == activeServerUrl) return;
  activeServerUrl = url;
  if (prefs.begin("trmnl", false)) {
    prefs.putString("server_url", url);
    prefs.end();
  }
  Serial.printf("[NVS] Обновлён адрес сервера: %s\n", activeServerUrl.c_str());
}

bool discoverServerUrl() {
  if (WiFi.status() != WL_CONNECTED) return false;
  lastDiscoveryMs = millis();

  WiFiUDP udp;
  if (!udp.begin(DISCOVERY_UDP_PORT + 1)) {
    Serial.println("[UDP] Не удалось открыть сокет автопоиска");
    return false;
  }

  const IPAddress bcastAll(255, 255, 255, 255);
  const IPAddress bcastSubnet = WiFi.broadcastIP();
  const char *magic = DISCOVERY_MAGIC;
  const size_t magicLen = strlen(magic);

  Serial.printf("[UDP] Поиск сервера TRMNL (порт %d)...\n", DISCOVERY_UDP_PORT);

  uint32_t startMs = millis();
  int attempts = 0;
  uint32_t lastSendMs = 0;
  bool found = false;

  while ((millis() - startMs) < DISCOVERY_TIMEOUT_MS) {
    if (attempts < 2 && (millis() - lastSendMs) >= 350) {
      udp.beginPacket(bcastAll, DISCOVERY_UDP_PORT);
      udp.write((const uint8_t *)magic, magicLen);
      udp.endPacket();

      if (bcastSubnet != bcastAll) {
        udp.beginPacket(bcastSubnet, DISCOVERY_UDP_PORT);
        udp.write((const uint8_t *)magic, magicLen);
        udp.endPacket();
      }
      lastSendMs = millis();
      attempts++;
    }

    int packetSize = udp.parsePacket();
    if (packetSize > 0) {
      char buf[256];
      int len = udp.read(buf, sizeof(buf) - 1);
      if (len > 0) {
        buf[len] = '\0';
        JsonDocument doc;
        if (!deserializeJson(doc, buf)) {
          const char *svc = doc["service"] | "";
          if (strcmp(svc, "trmnl") == 0) {
            int port = doc["port"] | 8090;
            String foundUrl = String("http://") + udp.remoteIP().toString() + ":" + String(port);
            Serial.printf("[UDP] Найден сервер: %s\n", foundUrl.c_str());
            saveServerUrl(foundUrl);
            found = true;
            break;
          }
        }
      }
    }
    delay(15);
  }

  udp.stop();
  if (!found) {
    Serial.printf("[UDP] Сервер не найден, остаётся %s\n", activeServerUrl.c_str());
  }
  return found;
}

// -------------------- ArduinoOTA (обновление по Wi-Fi) --------------------

void setupOTA() {
#if OTA_ENABLED
  ArduinoOTA.setPort(OTA_PORT);
  ArduinoOTA.setHostname(OTA_HOSTNAME);
  if (strlen(OTA_PASSWORD) > 0) {
    ArduinoOTA.setPassword(OTA_PASSWORD);
  }

  ArduinoOTA.onStart([]() {
    otaInProgress = true;
    Serial.println("[OTA] Начинаю обновление прошивки...");
  });

  ArduinoOTA.onEnd([]() {
    otaInProgress = false;
    Serial.println("\n[OTA] Готово! Перезагрузка...");
  });

  ArduinoOTA.onProgress([](unsigned int progress, unsigned int total) {
    static unsigned int lastPct = 999;
    unsigned int pct = total ? (progress * 100U) / total : 0;
    if (pct != lastPct && (pct % 10 == 0 || pct == 100)) {
      lastPct = pct;
      Serial.printf("[OTA] Прогресс: %u%%\n", pct);
    }
  });

  ArduinoOTA.onError([](ota_error_t error) {
    otaInProgress = false;
    Serial.printf("[OTA] Ошибка [%u]\n", (unsigned)error);
  });

  ArduinoOTA.begin();
  Serial.printf("[OTA] Активно: %s.local:%d\n", OTA_HOSTNAME, OTA_PORT);
#endif
}

// -------------------- HTTP-обмен с сервером --------------------

void sendDeviceEvent(const String &eventName, const String &value) {
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = activeServerUrl + "/api/device/event";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) return;

  http.addHeader("Content-Type", "application/json");
  JsonDocument doc;
  doc["event"] = eventName;
  doc["value"] = value;
  doc["mac"] = WiFi.macAddress();

  String body;
  serializeJson(doc, body);
  http.POST(body);
  http.end();
}

static size_t readExactInto(HTTPClient &http, WiFiClient *stream, uint8_t *dst, size_t count) {
  size_t totalRead = 0;
  uint32_t startMs = millis();
  while (totalRead < count && (millis() - startMs) < HTTP_TIMEOUT_MS) {
    size_t avail = stream->available();
    if (avail > 0) {
      size_t toRead = min(avail, count - totalRead);
      int r = stream->readBytes(dst + totalRead, toRead);
      if (r > 0) totalRead += r;
    } else if (!http.connected()) {
      break;
    } else {
      delay(2);
    }
  }
  return totalRead;
}

bool downloadAndDisplayFrame(const String &expectedHash, const String &refreshMode) {
  if (WiFi.status() != WL_CONNECTED) return false;
  if (!bwReady) {
    Serial.println("[MEM] bwStrips не выделены!");
    return false;
  }

  HTTPClient http;
  String url = activeServerUrl + "/api/device/frame.bin?client=esp32";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) {
    Serial.println("[HTTP] Не удалось открыть URL frame.bin");
    return false;
  }

  const char *headerKeys[] = {"X-Frame-Hash", "X-Refresh-Mode", "X-Active-Mode", "X-Color-Planes"};
  http.collectHeaders(headerKeys, 4);

  int code = http.GET();
  if (code != HTTP_CODE_OK) {
    Serial.printf("[HTTP] frame.bin вернул код %d\n", code);
    http.end();
    return false;
  }

  int contentLength = http.getSize();
  String hdrPlanes = http.header("X-Color-Planes");
  bool expectTwoPlanes = (hdrPlanes == "2") || (contentLength == (int)(PLANE_BYTES * 2));

  if (contentLength > 0 && contentLength != (int)PLANE_BYTES && contentLength != (int)(PLANE_BYTES * 2)) {
    Serial.printf("[HTTP] Неверный размер кадра: %d (ожидалось %d или %d)\n",
                  contentLength, (int)PLANE_BYTES, (int)(PLANE_BYTES * 2));
    http.end();
    return false;
  }

  WiFiClient *stream = http.getStreamPtr();
  size_t bwRead = 0;
  for (uint8_t s = 0; s < STRIP_COUNT; s++) {
    size_t got = readExactInto(http, stream, bwStrips[s], STRIP_BYTES);
    bwRead += got;
    if (got != STRIP_BYTES) break;
  }
  size_t redRead = 0;
  hasRedPlane = false;

  if (bwRead == PLANE_BYTES && expectTwoPlanes) {
    if (redReady) {
      for (uint8_t s = 0; s < STRIP_COUNT; s++) {
        size_t got = readExactInto(http, stream, redStrips[s], STRIP_BYTES);
        redRead += got;
        if (got != STRIP_BYTES) break;
      }
      hasRedPlane = (redRead == PLANE_BYTES);
    } else {
      // Если красный буфер не выделен — дочитываем поток в пустоту, чтобы корректно закрыть соединение
      uint8_t sink[256];
      size_t remain = PLANE_BYTES;
      while (remain > 0 && http.connected()) {
        size_t chunk = min(remain, sizeof(sink));
        size_t got = readExactInto(http, stream, sink, chunk);
        if (got == 0) break;
        remain -= got;
      }
    }
  }

  String hdrHash = http.header("X-Frame-Hash");
  String hdrRefresh = http.header("X-Refresh-Mode");
  String hdrMode = http.header("X-Active-Mode");
  http.end();

  if (bwRead != PLANE_BYTES || (expectTwoPlanes && redReady && !hasRedPlane)) {
    Serial.printf("[HTTP] Недополучен кадр: bw=%u red=%u (expect2=%d)\n",
                  (unsigned)bwRead, (unsigned)redRead, (int)expectTwoPlanes);
    return false;
  }

  String finalHash = hdrHash.length() ? hdrHash : expectedHash;
  String finalRefresh = hdrRefresh.length() ? hdrRefresh : refreshMode;
  bool useFull = (finalRefresh == "full") || currentHash.isEmpty();

  Serial.printf("[EPD] Отрисовка %s (%s, %s), hash=%s\n",
                hdrMode.c_str(),
                useFull ? "FULL" : "PARTIAL",
                hasRedPlane ? "3-COLOR" : "BW",
                finalHash.c_str());

  drawFrameBuffer(useFull);

  currentHash = finalHash;
  if (hdrMode.length()) currentMode = hdrMode;
  return true;
}

bool doHeartbeatAndSync(bool forceFetch = false) {
  if (WiFi.status() != WL_CONNECTED) return false;

  HTTPClient http;
  String url = activeServerUrl + "/api/device/heartbeat";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) return false;

  http.addHeader("Content-Type", "application/json");
  JsonDocument req;
  req["mac"] = WiFi.macAddress();
  req["ip"] = WiFi.localIP().toString();
  req["push_port"] = DEVICE_HTTP_PORT;
  req["rssi"] = WiFi.RSSI();
  req["free_heap"] = ESP.getFreeHeap();
  req["uptime_sec"] = millis() / 1000;
  req["last_hash"] = forceFetch ? "" : currentHash;
  req["firmware"] = FW_VERSION;

  String body;
  serializeJson(req, body);
  int code = http.POST(body);

  if (code != HTTP_CODE_OK) {
    Serial.printf("[HTTP] heartbeat ошибка (%s): %d\n", activeServerUrl.c_str(), code);
    http.end();
    return false;
  }

  String respText = http.getString();
  http.end();

  JsonDocument resp;
  DeserializationError err = deserializeJson(resp, respText);
  if (err) {
    Serial.printf("[JSON] Ошибка разбора ответа heartbeat: %s\n", err.c_str());
    return false;
  }

  if (resp["poll_interval_ms"].is<uint32_t>()) {
    uint32_t p = resp["poll_interval_ms"].as<uint32_t>();
    if (p >= 500 && p <= 60000) pollIntervalMs = p;
  }

  bool needsUpdate = resp["needs_update"] | false;
  String newHash = resp["frame_hash"] | "";
  String refreshMode = resp["refresh_mode"] | "partial";

  if (needsUpdate || forceFetch || (newHash.length() && newHash != currentHash)) {
    downloadAndDisplayFrame(newHash, refreshMode);
  }
  return true;
}

// -------------------- Локальный HTTP-сервер ESP32 --------------------

void handleLocalStatus() {
  JsonDocument doc;
  doc["ok"] = true;
  doc["firmware"] = FW_VERSION;
  doc["ip"] = WiFi.localIP().toString();
  doc["mac"] = WiFi.macAddress();
  doc["rssi"] = WiFi.RSSI();
  doc["free_heap"] = ESP.getFreeHeap();
  doc["uptime_sec"] = millis() / 1000;
  doc["frame_hash"] = currentHash;
  doc["mode"] = currentMode;
  doc["partial_count"] = partialCount;
  doc["has_red_plane"] = hasRedPlane;
  doc["red_ready"] = redReady;
  doc["max_alloc_heap"] = ESP.getMaxAllocHeap();
  doc["resolution"] = String(display.width()) + "x" + String(display.height());
  doc["server_url"] = activeServerUrl;
#if OTA_ENABLED
  doc["ota_host"] = String(OTA_HOSTNAME) + ".local";
#endif

  String out;
  serializeJson(doc, out);
  localServer.send(200, "application/json", out);
}

void handleLocalRefresh() {
  if (localServer.hasArg("plain")) {
    JsonDocument doc;
    if (!deserializeJson(doc, localServer.arg("plain"))) {
      pendingRefreshMode = doc["refresh_mode"] | "partial";
    }
  }
  refreshRequested = true;
  localServer.send(200, "application/json", "{\"ok\":true,\"queued\":true}");
}

void handleLocalDiscover() {
  bool found = discoverServerUrl();
  if (found) {
    failedHeartbeats = 0;
    refreshRequested = true;
  }
  JsonDocument doc;
  doc["ok"] = true;
  doc["found"] = found;
  doc["server_url"] = activeServerUrl;
  String out;
  serializeJson(doc, out);
  localServer.send(200, "application/json", out);
}

void handleLocalMode() {
  if (localServer.hasArg("plain")) {
    JsonDocument doc;
    if (!deserializeJson(doc, localServer.arg("plain"))) {
      String mode = doc["mode"] | "next";
      sendDeviceEvent("button_press", mode);
      refreshRequested = true;
    }
  }
  localServer.send(200, "application/json", "{\"ok\":true}");
}

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[WiFi] Подключение к %s", WIFI_SSID);

  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - start) < 20000) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("[WiFi] Подключено! IP: %s, RSSI: %d dBm\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());
  } else {
    Serial.println("[WiFi] Не удалось подключиться.");
    showStatusScreen("Wi-Fi Error",
                     String("SSID: ") + WIFI_SSID,
                     "Check firmware/include/config.h");
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== TRMNL 7.5\" 3-Color E-Ink Client FW " FW_VERSION " ===");

  int bwOk = 0;
  for (uint8_t s = 0; s < STRIP_COUNT; s++) {
    bwStrips[s] = (uint8_t *)malloc(STRIP_BYTES);
    if (bwStrips[s]) {
      bwOk++;
    } else {
      break;
    }
  }
  bwReady = (bwOk == STRIP_COUNT);

  int redOk = 0;
#if defined(PANEL_IS_3COLOR)
  for (uint8_t s = 0; s < STRIP_COUNT; s++) {
    redStrips[s] = (uint8_t *)malloc(STRIP_BYTES);
    if (redStrips[s]) {
      redOk++;
    } else {
      break;
    }
  }
  redReady = (redOk == STRIP_COUNT);
  if (!redReady) {
    for (uint8_t s = 0; s < STRIP_COUNT; s++) {
      if (redStrips[s]) {
        free(redStrips[s]);
        redStrips[s] = nullptr;
      }
    }
    redOk = 0;
  }
#endif
  Serial.printf("[MEM] bw=%d/%d red=%d/%d strip=%dB free_heap=%u max_alloc=%u\n",
                bwOk, STRIP_COUNT, redOk, STRIP_COUNT, (int)STRIP_BYTES,
                (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMaxAllocHeap());

  // КРИТИЧНО для Waveshare e-Paper ESP32 Driver Board (Arduino-ESP32 3.x/4.x):
  epdSpi.begin(EPD_SCK, -1, EPD_MOSI, EPD_CS);
  display.epd2.selectSPI(epdSpi, SPISettings(4000000, MSBFIRST, SPI_MODE0));
  display.init(115200, true, 10, false);
  display.setRotation(0);
  Serial.printf("[EPD] %dx%d HSPI(SCK=%d,MOSI=%d,CS=%d) DC=%d RST=%d BUSY=%d (level=%d)\n",
                display.width(), display.height(),
                EPD_SCK, EPD_MOSI, EPD_CS, EPD_DC, EPD_RST, EPD_BUSY, digitalRead(EPD_BUSY));

  loadSavedServerUrl();
  connectWiFi();

  if (WiFi.status() == WL_CONNECTED) {
    discoverServerUrl();
    setupOTA();
  }

  localServer.on("/status", HTTP_GET, handleLocalStatus);
  localServer.on("/refresh", HTTP_POST, handleLocalRefresh);
  localServer.on("/discover", HTTP_POST, handleLocalDiscover);
  localServer.on("/mode", HTTP_POST, handleLocalMode);
  localServer.begin();
  Serial.printf("[HTTP] Локальный push-сервер запущен на порту %d\n", DEVICE_HTTP_PORT);

  if (WiFi.status() == WL_CONNECTED) {
#if !defined(PANEL_IS_3COLOR)
    showStatusScreen("TRMNL 7.5\" Ready",
                     String("IP: ") + WiFi.localIP().toString(),
                     String("Server: ") + activeServerUrl);
#endif
    sendDeviceEvent("boot", FW_VERSION);
    if (doHeartbeatAndSync(true)) {
      failedHeartbeats = 0;
    } else {
      failedHeartbeats = 1;
    }
  }
  lastPollMs = millis();
}

void loop() {
#if OTA_ENABLED
  ArduinoOTA.handle();
  if (otaInProgress) return;
#endif

  localServer.handleClient();

  if (WiFi.status() != WL_CONNECTED) {
    delay(3000);
    connectWiFi();
    if (WiFi.status() == WL_CONNECTED) {
      discoverServerUrl();
      setupOTA();
    }
    return;
  }

  if (refreshRequested) {
    refreshRequested = false;
    downloadAndDisplayFrame("", pendingRefreshMode);
    lastPollMs = millis();
    return;
  }

  if (millis() - lastPollMs >= pollIntervalMs) {
    lastPollMs = millis();
    if (doHeartbeatAndSync(false)) {
      failedHeartbeats = 0;
    } else {
      failedHeartbeats++;
      if (failedHeartbeats >= DISCOVERY_RETRY_AFTER && (millis() - lastDiscoveryMs) >= 15000) {
        if (discoverServerUrl()) {
          failedHeartbeats = 0;
          doHeartbeatAndSync(true);
        }
      }
    }
  }
}
