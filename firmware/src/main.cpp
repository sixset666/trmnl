/*
 * TRMNL 7.5" E-Ink — тонкий клиент для Waveshare e-Paper ESP32 Driver Board.
 *
 * Архитектура:
 * - Постоянное питание от USB (быстрый отклик ~1-2 сек на хоткеи с ПК).
 * - Двусторонний HTTP-обмен:
 *     ESP32 -> Server: POST /api/device/heartbeat (телеметрия, last_hash)
 *     ESP32 -> Server: GET  /api/device/frame.bin (сырой 1-bit кадр 48 000 байт)
 *     ESP32 -> Server: POST /api/device/event     (события кнопок/ошибок/старта)
 *     Server -> ESP32: POST http://<ESP32_IP>/refresh (мгновенный триггер обновления)
 *     Server -> ESP32: GET  http://<ESP32_IP>/status  (телеметрия)
 *
 * Формат байтов frame.bin:
 *   Сервер уже инвертирует биты (1 = чёрный, 0 = белый) специально под
 *   display.drawBitmap(0, 0, frameBuffer, 800, 480, GxEPD_BLACK, GxEPD_WHITE).
 */

#include <Arduino.h>
#include <SPI.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <ArduinoJson.h>
#include <GxEPD2_BW.h>

#include "config.h"

// Выбор драйвера 7.5" дисплея
#if defined(PANEL_GDEY075T7)
  GxEPD2_BW<GxEPD2_750_GDEY075T7, GxEPD2_750_GDEY075T7::HEIGHT> display(
      GxEPD2_750_GDEY075T7(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#elif defined(PANEL_WAVESHARE_750_V1)
  GxEPD2_BW<GxEPD2_750, GxEPD2_750::HEIGHT> display(
      GxEPD2_750(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#else
  GxEPD2_BW<GxEPD2_750_T7, GxEPD2_750_T7::HEIGHT> display(
      GxEPD2_750_T7(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
#endif

// Статический буфер под ровно один кадр 800x480 1-bit (48 000 байт)
static uint8_t frameBuffer[FRAME_BYTES];

WebServer localServer(DEVICE_HTTP_PORT);

static String currentHash = "";
static String currentMode = "";
static String pendingRefreshMode = "full";
static bool refreshRequested = false;
static uint32_t lastPollMs = 0;
static uint32_t pollIntervalMs = POLL_INTERVAL_MS;
static uint16_t partialCount = 0;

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

    display.drawLine(40, 165, 760, 165, GxEPD_BLACK);

    display.setTextSize(2);
    display.setCursor(40, 195);
    display.print(line1);
    if (line2.length() > 0) {
      display.setCursor(40, 235);
      display.print(line2);
    }

    display.setTextSize(1);
    display.setCursor(40, 440);
    display.print("TRMNL 7.5 E-Ink FW " FW_VERSION " | Server: " SERVER_URL);
  } while (display.nextPage());
}

void drawFrameBuffer(bool useFullRefresh) {
  if (useFullRefresh || partialCount >= MAX_PARTIAL_BEFORE_FULL) {
    display.setFullWindow();
    partialCount = 0;
  } else {
    display.setPartialWindow(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT);
    partialCount++;
  }

  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    // Сервер присылает уже инвертированные биты: 1=чёрный, 0=белый
    display.drawBitmap(0, 0, frameBuffer, SCREEN_WIDTH, SCREEN_HEIGHT, GxEPD_BLACK, GxEPD_WHITE);
  } while (display.nextPage());
}

void sendDeviceEvent(const String &eventName, const String &value) {
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = String(SERVER_URL) + "/api/device/event";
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

bool downloadAndDisplayFrame(const String &expectedHash, const String &refreshMode) {
  if (WiFi.status() != WL_CONNECTED) return false;

  HTTPClient http;
  String url = String(SERVER_URL) + "/api/device/frame.bin?client=esp32";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) {
    Serial.println("[HTTP] Не удалось открыть URL frame.bin");
    return false;
  }

  const char *headerKeys[] = {"X-Frame-Hash", "X-Refresh-Mode", "X-Active-Mode"};
  http.collectHeaders(headerKeys, 3);

  int code = http.GET();
  if (code != HTTP_CODE_OK) {
    Serial.printf("[HTTP] frame.bin вернул код %d\n", code);
    http.end();
    return false;
  }

  int contentLength = http.getSize();
  if (contentLength > 0 && contentLength != FRAME_BYTES) {
    Serial.printf("[HTTP] Неверный размер кадра: %d (ожидалось %d)\n", contentLength, FRAME_BYTES);
    http.end();
    return false;
  }

  WiFiClient *stream = http.getStreamPtr();
  size_t totalRead = 0;
  uint32_t startMs = millis();

  while (totalRead < FRAME_BYTES && (millis() - startMs) < HTTP_TIMEOUT_MS) {
    size_t avail = stream->available();
    if (avail > 0) {
      size_t toRead = min(avail, (size_t)(FRAME_BYTES - totalRead));
      int r = stream->readBytes(frameBuffer + totalRead, toRead);
      if (r > 0) totalRead += r;
    } else if (!http.connected()) {
      break;
    } else {
      delay(2);
    }
  }

  String hdrHash = http.header("X-Frame-Hash");
  String hdrRefresh = http.header("X-Refresh-Mode");
  String hdrMode = http.header("X-Active-Mode");
  http.end();

  if (totalRead != FRAME_BYTES) {
    Serial.printf("[HTTP] Недополучен кадр: %u / %d байт\n", (unsigned)totalRead, FRAME_BYTES);
    return false;
  }

  String finalHash = hdrHash.length() ? hdrHash : expectedHash;
  String finalRefresh = hdrRefresh.length() ? hdrRefresh : refreshMode;
  bool useFull = (finalRefresh == "full") || currentHash.isEmpty();

  Serial.printf("[EPD] Отрисовка %s (%s), hash=%s\n",
                hdrMode.c_str(), useFull ? "FULL" : "PARTIAL", finalHash.c_str());

  drawFrameBuffer(useFull);

  currentHash = finalHash;
  if (hdrMode.length()) currentMode = hdrMode;
  return true;
}

void doHeartbeatAndSync(bool forceFetch = false) {
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = String(SERVER_URL) + "/api/device/heartbeat";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) return;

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
    Serial.printf("[HTTP] heartbeat ошибка: %d\n", code);
    http.end();
    return;
  }

  String respText = http.getString();
  http.end();

  JsonDocument resp;
  DeserializationError err = deserializeJson(resp, respText);
  if (err) {
    Serial.printf("[JSON] Ошибка разбора ответа heartbeat: %s\n", err.c_str());
    return;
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

void handleLocalMode() {
  // Позволяет напрямую пробросить переключение режима через ESP32 на сервер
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
  WiFi.setSleep(false);  // минимальная задержка на push-запросы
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
  Serial.println("\n=== TRMNL 7.5\" E-Ink Client ===");

  // КРИТИЧНО для Waveshare e-Paper ESP32 Driver Board:
  // переназначаем SPI на нестандартные пины (13/12/14/15) ДО display.init()
  SPI.end();
  SPI.begin(EPD_SCK, EPD_MISO, EPD_MOSI, EPD_CS);

  display.init(115200, true, 2, false);
  display.setRotation(0);

  connectWiFi();

  localServer.on("/status", HTTP_GET, handleLocalStatus);
  localServer.on("/refresh", HTTP_POST, handleLocalRefresh);
  localServer.on("/mode", HTTP_POST, handleLocalMode);
  localServer.begin();
  Serial.printf("[HTTP] Локальный push-сервер запущен на порту %d\n", DEVICE_HTTP_PORT);

  if (WiFi.status() == WL_CONNECTED) {
    showStatusScreen("TRMNL 7.5\" Ready",
                     String("IP: ") + WiFi.localIP().toString(),
                     String("Server: ") + SERVER_URL);
    sendDeviceEvent("boot", FW_VERSION);
    doHeartbeatAndSync(true);
  }
  lastPollMs = millis();
}

void loop() {
  localServer.handleClient();

  if (WiFi.status() != WL_CONNECTED) {
    delay(3000);
    connectWiFi();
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
    doHeartbeatAndSync(false);
  }
}
