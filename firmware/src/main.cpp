/*
 * TRMNL 7.5" 3-Color E-Ink (FW 1.3.10) — тонкий клиент для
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
#include "frame_delta.h"

// Старые локальные config.h содержат версию. Номер относится к коду, а не к Wi-Fi.
#ifdef FW_VERSION
  #undef FW_VERSION
#endif
#define FW_VERSION "1.4.0"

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
  class Hink075Display : public GxEPD2_750c_Z90 {
  public:
    Hink075Display(int16_t cs, int16_t dc, int16_t rst, int16_t busy)
        : GxEPD2_750c_Z90(cs, dc, rst, busy) {
      // На этой панели штатный цикл измерен в ~30 с; лимит библиотеки 25 с мал.
      _busy_timeout = 45000000;
    }
  };
  GxEPD2_3C<Hink075Display, Hink075Display::HEIGHT / 8> display(
      Hink075Display(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));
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

static_assert(SCREEN_WIDTH == decltype(display.epd2)::WIDTH &&
              SCREEN_HEIGHT == decltype(display.epd2)::HEIGHT,
              "Размер кадра не совпадает с выбранным драйвером панели");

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
#ifndef DEVICE_TOKEN
#define DEVICE_TOKEN ""
#endif
static String activeDeviceToken = DEVICE_TOKEN;
static String activeProfileId = "";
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
static uint32_t lastDrawMs = 0;
static uint32_t lastFrameWriteMs = 0;
static uint32_t lastPanelRefreshMs = 0;
// После оборванной загрузки буфер уже может отличаться от физического экрана.
static bool frameBufferValid = false;

#if defined(PANEL_IS_3COLOR)
// Настройки быстрого Ч/Б режима для SSD1677 (Split-Phase LUT v4 — конфиг E1: ±13V, ~50+ Гц, анти-гостинг)
static String fastMode = "color";    // Штатная OTP-последовательность: приоритет качества
static bool fastInvert = false;      // инверсия полярности при необходимости
static uint8_t fastShake = 8;        // Group 0 фаза A (короткая встряска VSH1)
static uint8_t fastClear = 14;       // Group 0 фазы B+C (чистое выбеливание VSL без розового)
static uint8_t fastHold = 18;        // Group 1 фазы A+B (чистая запись чёрного VSH1 при LUT1=VSS)
static uint8_t fastTrim = 0;         // Group 2 опциональная добелка фона (0..20)
static uint8_t fastRp = 1;           // Повторы очистки Group 0 (1 = 2 прохода, убирает тени)
static uint8_t fastFps = 0x33;       // Частота кадров LUT (0x33 = быстрый импульс, не поднимает красный)
static uint8_t fastVsh = 55;         // cmd 0x04 VSH1: 55 (0x37) ≈ +13V — чёткий чёрный без розового
static uint8_t fastVsl = 42;         // cmd 0x04 VSL:  42 (0x2A) ≈ -13V — чистый белый без розового
static uint8_t fastVgh = 0;          // cmd 0x03 VGH:  0=OTP
static uint8_t fastVcom = 0;         // cmd 0x2C VCOM: 0=OTP
static bool localRedrawRequested = false;
// Эксперимент включается явно через /partial_cfg; выбранные настройки хранятся в NVS.
static bool partialUpdatesEnabled = false;
static uint8_t partialWhiteFrames = 80;
static uint8_t partialBlackFrames = 24;
static uint8_t focusRefreshIntervalSec = 5;
static uint16_t partialUpdateCount = 0;
static uint32_t partialUpdateTotal = 0;
static uint32_t lastFullRefreshMs = 0;
static FrameDelta frameDelta;
static PartialCleanup partialCleanup;
static const char *lastRefreshKind = "none";
#endif

// -------------------- Вспомогательные функции --------------------

void showStatusScreen(const String &title, const String &line1, const String &line2 = "") {
  frameBufferValid = false;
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

#if defined(PANEL_IS_3COLOR)
// -------------------- Низкоуровневый SSD1677 FAST BW (custom LUT) --------------------

static const SPISettings kSsdSpiSettings(4000000, MSBFIRST, SPI_MODE0);

static void ssdCmd(uint8_t cmd) {
  epdSpi.beginTransaction(kSsdSpiSettings);
  digitalWrite(EPD_DC, LOW);
  digitalWrite(EPD_CS, LOW);
  epdSpi.transfer(cmd);
  digitalWrite(EPD_CS, HIGH);
  epdSpi.endTransaction();
}

static void ssdData(uint8_t d) {
  epdSpi.beginTransaction(kSsdSpiSettings);
  digitalWrite(EPD_DC, HIGH);
  digitalWrite(EPD_CS, LOW);
  epdSpi.transfer(d);
  digitalWrite(EPD_CS, HIGH);
  epdSpi.endTransaction();
}

static void ssdDataBuf(const uint8_t *buf, size_t len) {
  if (!buf || len == 0) return;
  epdSpi.beginTransaction(kSsdSpiSettings);
  digitalWrite(EPD_DC, HIGH);
  digitalWrite(EPD_CS, LOW);
  for (size_t i = 0; i < len; i++) {
    epdSpi.transfer(buf[i]);
  }
  digitalWrite(EPD_CS, HIGH);
  epdSpi.endTransaction();
}

static uint32_t ssdWaitBusy(const char *tag, uint32_t timeoutMs = 15000) {
  uint32_t startMs = millis();
  while (digitalRead(EPD_BUSY) == HIGH) {
    if ((millis() - startMs) >= timeoutMs) {
      uint32_t elapsed = millis() - startMs;
      Serial.printf("[SSD1677] %s TIMEOUT after %u ms\n", tag, (unsigned)elapsed);
      return elapsed;
    }
    delay(2);
  }
  uint32_t elapsed = millis() - startMs;
  Serial.printf("[SSD1677] %s done in %u ms\n", tag, (unsigned)elapsed);
  return elapsed;
}

static bool frameHasRedInk() {
  if (!hasRedPlane || frameDelta.holdsPrevious()) return false;
  if (!redReady) return true;
  for (uint8_t s = 0; s < STRIP_COUNT; ++s)
    for (size_t i = 0; i < STRIP_BYTES; ++i)
      if (redStrips[s][i]) return true;
  return false;
}

static bool drawFrameDelta() {
  const uint32_t startMs = millis();
  digitalWrite(EPD_RST, LOW); delay(10);
  digitalWrite(EPD_RST, HIGH); delay(10);
  ssdCmd(0x12);
  ssdWaitBusy("PARTIAL_RESET", 2000);
  if (digitalRead(EPD_BUSY) == HIGH) return false;

  ssdCmd(0x0C);
  const uint8_t booster[] = {0xAE, 0xC7, 0xC3, 0xC0, 0x40};
  ssdDataBuf(booster, sizeof(booster));
  ssdCmd(0x01); ssdData(0x0F); ssdData(0x02); ssdData(0x00);
  ssdCmd(0x11); ssdData(0x03);
  ssdCmd(0x44); ssdData(0x00); ssdData(0x00); ssdData(0x6F); ssdData(0x03);
  ssdCmd(0x45); ssdData(0x00); ssdData(0x00); ssdData(0x0F); ssdData(0x02);
  ssdCmd(0x18); ssdData(0x80);
  // Сначала заводские напряжения; никаких ручных переопределений VSH/VSL/VCOM.
  ssdCmd(0x22); ssdData(0xB1); ssdCmd(0x20);
  ssdWaitBusy("PARTIAL_OTP", 2000);
  if (digitalRead(EPD_BUSY) == HIGH) return false;

  // Mode 2: old/new RAM. Ping-pong выключен: обе плоскости задаём каждый раз.
  // Применение к HINK BWR: andelf.github.io/blog/2023/12/17/10-2-inch-3-color-esl/
  const uint8_t options[] = {0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0x0F, 0xFF, 0xFF, 0xFF, 0xFF};
  ssdCmd(0x37); ssdDataBuf(options, sizeof(options));
  ssdCmd(0x3C); ssdData(0xC0); // Рамка Hi-Z, не мигает вместе с цифрами.
  ssdCmd(0x21); ssdData(0x00); ssdData(0x00); // Обе RAM активны.
  uint8_t lut[105];
  FrameDelta::makeLut(lut, partialWhiteFrames, partialBlackFrames);
  ssdCmd(0x32); ssdDataBuf(lut, sizeof(lut));

  uint8_t row[SCREEN_WIDTH / 8];
  for (uint8_t plane = 0; plane < 2; ++plane) {
    ssdCmd(0x4E); ssdData(0x00); ssdData(0x00);
    ssdCmd(0x4F); ssdData(0x00); ssdData(0x00);
    ssdCmd(plane ? 0x26 : 0x24);
    for (size_t y = 0; y < SCREEN_HEIGHT; ++y) {
      for (size_t xByte = 0; xByte < sizeof(row); ++xByte) {
        size_t pos = y * sizeof(row) + xByte;
        uint8_t ink = (plane ? redStrips : bwStrips)[pos / STRIP_BYTES][pos % STRIP_BYTES];
        row[xByte] = FrameDelta::ramByte(ink);
      }
      ssdDataBuf(row, sizeof(row));
    }
  }
  lastFrameWriteMs = millis() - startMs;
  ssdCmd(0x22); ssdData(0xCF); ssdCmd(0x20);
  // Не подтверждаем новый кадр, если контроллер вообще не запустил цикл.
  const uint32_t refreshStartMs = millis();
  while (digitalRead(EPD_BUSY) != HIGH && millis() - refreshStartMs < 100) delay(1);
  if (digitalRead(EPD_BUSY) != HIGH) {
    Serial.println("[PARTIAL] Контроллер не подтвердил запуск обновления");
    return false;
  }
  ssdWaitBusy("FRAME_PARTIAL", 45000);
  lastPanelRefreshMs = millis() - refreshStartMs;
  lastDrawMs = millis() - startMs;
  if (digitalRead(EPD_BUSY) == HIGH) return false;
  ++partialUpdateCount;
  ++partialUpdateTotal;
  lastRefreshKind = "differential";
  Serial.printf("[PARTIAL] Локальное обновление: %u ms, после очистки: %u\n",
                (unsigned)lastDrawMs, (unsigned)partialUpdateCount);
  return true;
}

static bool drawFrameBufferFastBW() {
  if (!bwReady) {
    Serial.println("[EPD] bwStrips не выделены!");
    return false;
  }

  // 1. Аппаратный и программный сброс контроллера SSD1677
  digitalWrite(EPD_RST, LOW);
  delay(10);
  digitalWrite(EPD_RST, HIGH);
  delay(10);
  ssdCmd(0x12);  // SWRESET
  ssdWaitBusy("SWRESET", 2000);
  if (digitalRead(EPD_BUSY) == HIGH) return false;

  // 2. Штатная инициализация GDEH075Z90 (точно как в GxEPD2_750c_Z90::_InitDisplay)
  ssdCmd(0x0C);  // Booster Soft start setting
  ssdData(0xAE); ssdData(0xC7); ssdData(0xC3); ssdData(0xC0); ssdData(0x40);

  ssdCmd(0x01);  // Set MUX as 527
  ssdData(0x0F); ssdData(0x02); ssdData(0x00);

  ssdCmd(0x11);  // Data entry mode (X inc, Y inc)
  ssdData(0x03);

  ssdCmd(0x44);  // RAM X start/end: 0..879
  ssdData(0x00); ssdData(0x00); ssdData(0x6F); ssdData(0x03);

  ssdCmd(0x45);  // RAM Y start/end: 0..527
  ssdData(0x00); ssdData(0x00); ssdData(0x0F); ssdData(0x02);

  ssdCmd(0x3C);  // Border waveform control
  ssdData(0x01); // LUT1, for white

  ssdCmd(0x18);  // Temperature sensor selection
  ssdData(0x80); // internal temperature sensor

  // Загружаем заводские напряжения VGH/VSH1/VSH2/VSL/VCOM из OTP (без долгого refresh)
  ssdCmd(0x22);
  ssdData(0xB1);
  ssdCmd(0x20);
  ssdWaitBusy("OTP_VOLT", 2000);
  if (digitalRead(EPD_BUSY) == HIGH) return false;

  if (fastVgh > 0) {
    ssdCmd(0x03);
    ssdData(fastVgh);
  }
  if (fastVsh > 0 || fastVsl > 0) {
    ssdCmd(0x04);
    ssdData(fastVsh > 0 ? fastVsh : 0x41);
    ssdData(0xA8);
    ssdData(fastVsl > 0 ? fastVsl : 0x32);
  }
  if (fastVcom > 0) {
    ssdCmd(0x2C);
    ssdData(fastVcom);
  }

  // 3. Split-Phase 105-байтная LUT v3 Max-White
  uint8_t lut[105];
  memset(lut, 0, sizeof(lut));

  // Group 0: ОДИНАКОВАЯ очистка всего экрана в максимально чистый белый
  //   0x68 = 01 10 10 00 (A=VSH1 коротко, B=VSL, C=VSL, D=VSS пауза)
  // Group 1: ЧИСТАЯ запись ТОЛЬКО чёрного (LUT0=VSH1), пока белые пиксели в VSS (0V) — НОЛЬ cross-talk!
  //   LUT0 = 0x55 (01 01 01 01), LUT1 = 0x00 (00 00 00 00)
  // Group 2 (опционально, если fastTrim > 0): мягкая добелка фона (LUT1=0x80 VSL, LUT0=0x00 VSS)
  lut[0]  = 0x68; lut[1]  = 0x55; lut[2]  = 0x00;
  lut[10] = 0x68; lut[11] = 0x00; lut[12] = (fastTrim > 0) ? 0x80 : 0x00;
  lut[20] = lut[0];  lut[21] = lut[1];  lut[22] = lut[2];
  lut[30] = lut[10]; lut[31] = lut[11]; lut[32] = lut[12];

  // Group 0 timing: A=fastShake, B=fastClear, C=fastClear, D=2 (пауза), RP=fastRp
  lut[50] = fastShake; lut[51] = fastClear; lut[52] = fastClear; lut[53] = 2; lut[54] = fastRp;
  // Group 1 timing: A=fastHold, B=fastHold, C=0, D=0, RP=0
  lut[55] = fastHold;  lut[56] = fastHold;  lut[57] = 0;         lut[58] = 0; lut[59] = 0;
  // Group 2 timing: A=fastTrim (0 = пропуск группы)
  lut[60] = fastTrim;  lut[61] = 0;         lut[62] = 0;         lut[63] = 0; lut[64] = 0;

  // Frame rate control (0x11 ~= 33 Гц -> более глубокий белый без перекрутки кадров)
  lut[100] = fastFps; lut[101] = fastFps; lut[102] = fastFps; lut[103] = fastFps; lut[104] = fastFps;
  ssdCmd(0x32);
  ssdDataBuf(lut, sizeof(lut));

  // 4. Bypass RED RAM as 0
  ssdCmd(0x21);
  ssdData(0x40);
  ssdData(0x00);

  // 5. Запись объединённого Ч/Б кадра (чёрный | красный -> чёрные чернила) в RAM 0x24
  ssdCmd(0x4E); ssdData(0x00); ssdData(0x00);
  ssdCmd(0x4F); ssdData(0x00); ssdData(0x00);
  ssdCmd(0x24);

  uint8_t rowBuf[110];
  size_t pos = 0;
  for (uint8_t s = 0; s < STRIP_COUNT; s++) {
    const uint8_t *bw = bwStrips[s];
    const uint8_t *rd = (hasRedPlane && redReady && !frameDelta.holdsPrevious()) ? redStrips[s] : nullptr;
    for (size_t i = 0; i < STRIP_BYTES; i++) {
      uint8_t ink = bw[i] | (rd ? rd[i] : 0);
      rowBuf[pos++] = fastInvert ? ink : (uint8_t)(~ink);
      if (pos == sizeof(rowBuf)) {
        ssdDataBuf(rowBuf, pos);
        pos = 0;
      }
    }
  }
  if (pos > 0) {
    ssdDataBuf(rowBuf, pos);
  }

  // 6. Обнуляем RED RAM (0x26)
  ssdCmd(0x4E); ssdData(0x00); ssdData(0x00);
  ssdCmd(0x4F); ssdData(0x00); ssdData(0x00);
  ssdCmd(0x26);

  memset(rowBuf, 0x00, sizeof(rowBuf));
  size_t remain = PLANE_BYTES;
  while (remain > 0) {
    size_t chunk = (remain < sizeof(rowBuf)) ? remain : sizeof(rowBuf);
    ssdDataBuf(rowBuf, chunk);
    remain -= chunk;
  }

  // 7. Запускаем обновление по загруженной LUT (без перезагрузки OTP LUT)
  ssdCmd(0x22);
  ssdData(0xC7);
  ssdCmd(0x20);
  lastDrawMs = ssdWaitBusy("FAST_BW", 20000);
  return digitalRead(EPD_BUSY) != HIGH;
}
#endif

bool drawFrameBuffer(bool useFullRefresh) {
  if (!bwReady) {
    Serial.println("[EPD] bwStrips не выделены!");
    return false;
  }
  lastFrameWriteMs = 0;
  lastPanelRefreshMs = 0;

#if defined(PANEL_IS_3COLOR)
  partialUpdateCount = 0;
  lastRefreshKind = "full-otp";
  // Явная очистка должна выполнять штатный полный цикл даже в fast.
  bool wantColor3C = (fastMode == "color") || useFullRefresh;
  if (!wantColor3C) {
    lastRefreshKind = "fast-full";
    partialCount = 0;
    return drawFrameBufferFastBW();
  }
#endif

  const int16_t w = SCREEN_WIDTH;
  const int16_t h = SCREEN_HEIGHT;
  int16_t ox = (display.width() - w) / 2;
  int16_t oy = (display.height() - h) / 2;
  if (ox < 0) ox = 0;
  if (oy < 0) oy = 0;

#if defined(PANEL_IS_3COLOR)
  uint32_t drawStartMs = millis();
  partialCount = 0;
  // Кадр уже растеризован сервером: передаём полосы прямо в память панели.
  // invert=true переводит сетевое 1=чернила в 0=чёрный для writeImage().
  // Штатные инициализация, OTP и полный цикл GxEPD2 остаются прежними.
  for (uint8_t s = 0; s < STRIP_COUNT; s++) {
    display.epd2.writeImage(bwStrips[s], (hasRedPlane && redReady && !frameDelta.holdsPrevious()) ? redStrips[s] : nullptr,
                           ox, oy + (int16_t)s * STRIP_ROWS, w, STRIP_ROWS,
                           true, false, false);
  }
  lastFrameWriteMs = millis() - drawStartMs;
  uint32_t refreshStartMs = millis();
  display.epd2.refresh(false);
  lastPanelRefreshMs = millis() - refreshStartMs;
#else
  uint32_t drawStartMs = millis();
  if (useFullRefresh || partialCount >= MAX_PARTIAL_BEFORE_FULL) {
    display.setFullWindow();
    partialCount = 0;
  } else {
    display.setPartialWindow(0, 0, display.width(), display.height());
    partialCount++;
  }
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    for (uint8_t s = 0; s < STRIP_COUNT; s++) {
      int16_t sy = oy + (int16_t)s * STRIP_ROWS;
      // 1-й слой: чёрные чернила (1=чёрный, 0=прозрачно)
      display.drawBitmap(ox, sy, bwStrips[s], w, STRIP_ROWS, GxEPD_BLACK);
    }
  } while (display.nextPage());
#endif

#if defined(PANEL_IS_3COLOR)
  lastDrawMs = millis() - drawStartMs;
  if (digitalRead(EPD_BUSY) == HIGH) {
    Serial.println("[EPD] Полное обновление не завершилось: BUSY остаётся активным");
    return false;
  }
  display.powerOff();
  lastFullRefreshMs = millis();
  partialCleanup.afterFull();
  Serial.printf("[EPD] 3-COLOR done in %u ms\n", (unsigned)lastDrawMs);
  Serial.printf("[EPD] Запись: %u ms, обновление панели: %u ms\n",
                (unsigned)lastFrameWriteMs, (unsigned)lastPanelRefreshMs);
#else
  lastDrawMs = millis() - drawStartMs;
#endif
  return true;
}

// -------------------- NVS и UDP-автопоиск сервера --------------------

void loadSavedServerUrl() {
  if (prefs.begin("trmnl", true)) {
    String saved = prefs.getString("server_url", "");
    activeDeviceToken = prefs.getString("device_token", DEVICE_TOKEN);
    String savedCfgUrl = prefs.getString("cfg_url", "");
#if defined(PANEL_IS_3COLOR)
    String fm = prefs.getString("f4_mode", "color");
    if (fm == "hybrid" || fm == "fast" || fm == "color") fastMode = fm;
    fastInvert = prefs.getBool("fast_inv", false);
    fastShake = prefs.getUChar("f4_shake", 8);
    fastClear = prefs.getUChar("f4_clear", 14);
    fastHold = prefs.getUChar("f4_hold", 18);
    fastTrim = prefs.getUChar("f4_trim", 0);
    fastRp = prefs.getUChar("f4_rp", 1);
    fastFps = prefs.getUChar("f4_fps", 0x33);
    fastVsh = prefs.getUChar("f4_vsh", 55);
    fastVsl = prefs.getUChar("f4_vsl", 42);
    fastVgh = prefs.getUChar("f4_vgh", 0);
    fastVcom = prefs.getUChar("f4_vcom", 0);
    partialUpdatesEnabled = prefs.getBool("clk_on", false);
    partialWhiteFrames = constrain(prefs.getUChar("clk_white", 32), 1, 80);
    partialBlackFrames = constrain(prefs.getUChar("clk_black", 24), 1, 80);
    uint32_t cleanSec = prefs.getUInt("p_clean", 300);
    partialCleanup.setIntervalSeconds(cleanSec >= 60 && cleanSec <= 3600 && cleanSec % 60 == 0 ? cleanSec : 300);
    uint8_t focusSec = prefs.getUChar("p_focus", 5);
    focusRefreshIntervalSec = (focusSec == 5 || focusSec == 10 || focusSec == 15 || focusSec == 30 || focusSec == 60) ? focusSec : 5;
    Serial.printf("[NVS] LUT v4 (E1): mode=%s shake=%u clear=%u hold=%u rp=%u fps=0x%02X vsh=0x%02X vsl=0x%02X vgh=0x%02X vcom=0x%02X\n",
                  fastMode.c_str(), fastShake, fastClear, fastHold, fastRp, fastFps, fastVsh, fastVsl, fastVgh, fastVcom);
#endif
    prefs.end();

    // Если при перепрошивке изменили SERVER_URL в config.h — сбрасываем старый адрес из NVS
    if (activeDeviceToken.isEmpty() && savedCfgUrl != String(SERVER_URL)) {
      activeServerUrl = SERVER_URL;
      if (prefs.begin("trmnl", false)) {
        prefs.putString("cfg_url", SERVER_URL);
        prefs.putString("server_url", SERVER_URL);
        prefs.end();
      }
      Serial.printf("[NVS] Обновлён SERVER_URL из прошивки: %s\n", activeServerUrl.c_str());
    } else if (saved.startsWith("http://") || saved.startsWith("https://")) {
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
  // После привязки адрес фиксирован: ключ владельца не отправляем случайному серверу.
  if (!activeDeviceToken.isEmpty()) return false;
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
  if (activeDeviceToken.isEmpty()) return;
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = activeServerUrl + "/api/device/event";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) return;
  http.addHeader("Authorization", "Bearer " + activeDeviceToken);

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
  if (activeDeviceToken.isEmpty() || activeProfileId.isEmpty()) return false;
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

  const char *headerKeys[] = {"X-Frame-Hash", "X-Refresh-Mode", "X-Active-Mode", "X-Color-Planes", "X-Profile-ID"};
  http.addHeader("Authorization", "Bearer " + activeDeviceToken);
  http.collectHeaders(headerKeys, 5);

  int code = http.GET();
  if (code != HTTP_CODE_OK) {
    Serial.printf("[HTTP] frame.bin вернул код %d\n", code);
    http.end();
    return false;
  }

  if (http.header("X-Profile-ID") != activeProfileId) {
    Serial.println("[PROFILE] Кадр другого профиля отклонён");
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

  String hdrHash = http.header("X-Frame-Hash");
  String hdrRefresh = http.header("X-Refresh-Mode");
  String hdrMode = http.header("X-Active-Mode");
  // Push и heartbeat могут запросить один и тот же кадр подряд.
  // Смена страницы всегда очищает прежнее содержимое штатным полным циклом.
  // Явную очистку выполняем даже при неизменном изображении.
  bool pageChanged = hdrMode.length() && hdrMode != currentMode;
  bool useFull = pageChanged || (refreshMode == "full") || (hdrRefresh == "full");
#if defined(PANEL_IS_3COLOR)
  useFull = useFull || (partialUpdatesEnabled && fastMode == "color" &&
      frameBufferValid && partialCleanup.due(millis()));
#endif
  if (hdrHash.length() && hdrHash == currentHash && !useFull && frameBufferValid) {
    http.end();
    return true;
  }

#if defined(PANEL_IS_3COLOR)
  bool partialCandidate = partialUpdatesEnabled && fastMode == "color" && !useFull &&
      frameBufferValid && redReady && !frameHasRedInk();
  if (partialCandidate) frameDelta.capture(bwStrips, redStrips);
  else frameDelta.discardPrevious();
#endif
  frameBufferValid = false;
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
      uint8_t chunk[256];
      while (redRead < PLANE_BYTES) {
        size_t wanted = min(sizeof(chunk), PLANE_BYTES - redRead);
        size_t got = readExactInto(http, stream, chunk, wanted);
#if defined(PANEL_IS_3COLOR)
        frameDelta.receiveColor(redStrips, redRead, chunk, got);
#endif
        redRead += got;
        if (got != wanted) break;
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
        redRead += got;
      }
    }
  }

  http.end();

  if (bwRead != PLANE_BYTES || (expectTwoPlanes && redRead != PLANE_BYTES)) {
    Serial.printf("[HTTP] Недополучен кадр: bw=%u red=%u (expect2=%d)\n",
                  (unsigned)bwRead, (unsigned)redRead, (int)expectTwoPlanes);
    return false;
  }

  String finalHash = hdrHash.length() ? hdrHash : expectedHash;
#if defined(PANEL_IS_3COLOR)
  bool usePartial = partialCandidate && frameDelta.holdsPrevious() && !frameHasRedInk();
  bool wantColor3C = (fastMode == "color") || useFull;
  const char *modeTag = usePartial ? "DIFFERENTIAL" : (wantColor3C ? "QUALITY-OTP" : "FAST-BW");
#else
  useFull = useFull || currentHash.isEmpty();
  const char *modeTag = hasRedPlane ? "3-COLOR" : "BW";
#endif

  Serial.printf("[EPD] Отрисовка %s (%s, %s), hash=%s\n",
                hdrMode.c_str(),
                useFull ? "FULL" : "PARTIAL",
                modeTag,
                finalHash.c_str());

#if defined(PANEL_IS_3COLOR)
  if (usePartial) {
    bool clocksOnly = hdrMode == currentMode &&
        FrameDelta::onlyClockChanges(redStrips, bwStrips, hdrMode == "dashboard");
    if (!drawFrameDelta()) {
      partialUpdatesEnabled = false;
      currentHash = "";
      return false;
    }
    partialCleanup.afterPartial(millis(), clocksOnly);
  } else
#endif
  {
    if (!drawFrameBuffer(useFull)) return false;
  }
  frameBufferValid = true;

  currentHash = finalHash;
  if (hdrMode.length()) currentMode = hdrMode;
  return true;
}

bool doHeartbeatAndSync(bool forceFetch = false) {
  if (activeDeviceToken.isEmpty()) return false;
  if (WiFi.status() != WL_CONNECTED) return false;

  HTTPClient http;
  String url = activeServerUrl + "/api/device/heartbeat";
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(url)) return false;
  http.addHeader("Authorization", "Bearer " + activeDeviceToken);

  http.addHeader("Content-Type", "application/json");
  JsonDocument req;
  req["mac"] = WiFi.macAddress();
  req["ip"] = WiFi.localIP().toString();
  req["push_port"] = DEVICE_HTTP_PORT;
  req["rssi"] = WiFi.RSSI();
  req["free_heap"] = ESP.getFreeHeap();
  req["uptime_sec"] = millis() / 1000;
  req["last_hash"] = (forceFetch || !frameBufferValid) ? "" : currentHash;
  req["firmware"] = FW_VERSION;
#if defined(PANEL_IS_3COLOR)
  req["partial_updates_enabled"] = partialUpdatesEnabled && fastMode == "color";
  req["focus_refresh_interval_sec"] = focusRefreshIntervalSec;
  req["full_refresh_interval_sec"] = partialCleanup.intervalSeconds();
  req["cleanup_pending"] = partialCleanup.pending();
  req["cleanup_in_sec"] = partialCleanup.secondsLeft(millis());
#endif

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

  String profileId = resp["profile_id"] | "";
  if (profileId.isEmpty() || (!activeProfileId.isEmpty() && profileId != activeProfileId)) {
    Serial.println("[PROFILE] Сервер не подтвердил владельца экрана");
    return false;
  }
  activeProfileId = profileId;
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
  doc["last_draw_ms"] = lastDrawMs;
  doc["last_frame_write_ms"] = lastFrameWriteMs;
  doc["last_panel_refresh_ms"] = lastPanelRefreshMs;
  doc["frame_buffer_valid"] = frameBufferValid;
#if defined(PANEL_IS_3COLOR)
  doc["partial_updates_enabled"] = partialUpdatesEnabled;
  doc["partial_update_count"] = partialUpdateCount;
  doc["partial_update_total"] = partialUpdateTotal;
  doc["partial_white_frames"] = partialWhiteFrames;
  doc["partial_black_frames"] = partialBlackFrames;
  doc["full_refresh_interval_sec"] = partialCleanup.intervalSeconds();
  doc["focus_refresh_interval_sec"] = focusRefreshIntervalSec;
  doc["last_full_refresh_age_sec"] = (millis() - lastFullRefreshMs) / 1000;
  doc["cleanup_pending"] = partialCleanup.pending();
  doc["cleanup_in_sec"] = partialCleanup.secondsLeft(millis());
  doc["last_refresh_kind"] = lastRefreshKind;
  doc["fast_mode"] = fastMode;
  doc["fast_invert"] = fastInvert;
  doc["fast_shake"] = fastShake;
  doc["fast_clear"] = fastClear;
  doc["fast_hold"] = fastHold;
  doc["fast_trim"] = fastTrim;
  doc["fast_rp"] = fastRp;
  doc["fast_fps"] = fastFps;
  doc["fast_vsh"] = fastVsh;
  doc["fast_vsl"] = fastVsl;
  doc["fast_vgh"] = fastVgh;
  doc["fast_vcom"] = fastVcom;
  doc["lut_version"] = "split-v4-e1";
#endif
  doc["resolution"] = String(display.width()) + "x" + String(display.height());
  doc["server_url"] = activeServerUrl;
#if OTA_ENABLED
  doc["ota_host"] = String(OTA_HOSTNAME) + ".local";
#endif

  String out;
  serializeJson(doc, out);
  localServer.send(200, "application/json", out);
}

bool authorizeDeviceControl() {
  if (!activeDeviceToken.isEmpty() && localServer.header("Authorization") == "Bearer " + activeDeviceToken) return true;
  localServer.send(401, "application/json", "{\"ok\":false,\"error\":\"Device key required\"}");
  return false;
}

void handleAccountPage() {
  localServer.send(200, "text/html; charset=utf-8", R"HTML(<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Профиль экрана</title><style>body{font:16px sans-serif;max-width:460px;margin:40px auto;padding:16px}input,button{width:100%;padding:10px;margin:8px 0;box-sizing:border-box}</style><h1>Мой экран TRMNL</h1><p>Возьмите ключ экрана в настройках своего профиля «Делюг».</p><form method="post" action="/account"><label>Адрес сервера<input name="server_url" placeholder="http://192.168.1.10:8090" required></label><label>Ключ моего экрана<input name="device_token" type="password" autocomplete="off" required></label><label>Прежний ключ (если экран уже привязан)<input name="previous_token" type="password" autocomplete="off"></label><button>Привязать экран</button></form></html>)HTML");
}

void handleAccountSave() {
  if (!activeDeviceToken.isEmpty() && localServer.arg("previous_token") != activeDeviceToken
      && localServer.header("Authorization") != "Bearer " + activeDeviceToken) {
    localServer.send(403, "text/plain; charset=utf-8", "Нужен прежний ключ владельца экрана");
    return;
  }
  String url = localServer.arg("server_url");
  String token = localServer.arg("device_token");
  url.trim(); token.trim();
  while (url.endsWith("/")) url.remove(url.length() - 1);
  if (!(url.startsWith("http://") || url.startsWith("https://")) || url.length() > 200
      || token.length() < 32 || token.length() > 128) {
    localServer.send(400, "text/plain; charset=utf-8", "Проверьте адрес и ключ экрана");
    return;
  }
  if (!prefs.begin("trmnl", false)) {
    localServer.send(500, "text/plain; charset=utf-8", "Не удалось открыть настройки"); return;
  }
  bool saved = prefs.putString("server_url", url) > 0;
  saved = (prefs.putString("cfg_url", SERVER_URL) > 0) && saved;
  saved = (prefs.putString("device_token", token) > 0) && saved;
  prefs.end();
  if (!saved) { localServer.send(500, "text/plain; charset=utf-8", "Не удалось сохранить настройки"); return; }
  activeServerUrl = url;
  activeDeviceToken = token;
  activeProfileId = "";
  currentHash = "";
  frameBufferValid = false;
  failedHeartbeats = 0;
  pendingRefreshMode = "full";
  refreshRequested = true;
  localServer.send(200, "text/plain; charset=utf-8", "Экран привязан. Можно закрыть страницу.");
}

void handleLocalRefresh() {
  if (!authorizeDeviceControl()) return;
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
  if (!authorizeDeviceControl()) return;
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
  if (!authorizeDeviceControl()) return;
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

void handleLocalFastCfg() {
  if (!authorizeDeviceControl()) return;
#if defined(PANEL_IS_3COLOR)
  bool changed = false;
  if (localServer.hasArg("mode")) {
    String m = localServer.arg("mode");
    m.toLowerCase();
    if (m == "hybrid" || m == "fast" || m == "color") {
      fastMode = m;
      changed = true;
    }
  }
  if (localServer.hasArg("invert")) {
    fastInvert = (localServer.arg("invert").toInt() != 0);
    changed = true;
  }
  if (localServer.hasArg("shake")) {
    long v = localServer.arg("shake").toInt();
    if (v < 1) v = 1;
    if (v > 30) v = 30;
    fastShake = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("clear")) {
    long v = localServer.arg("clear").toInt();
    if (v < 1) v = 1;
    if (v > 40) v = 40;
    fastClear = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("hold")) {
    long v = localServer.arg("hold").toInt();
    if (v < 2) v = 2;
    if (v > 50) v = 50;
    fastHold = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("trim")) {
    long v = localServer.arg("trim").toInt();
    if (v < 0) v = 0;
    if (v > 20) v = 20;
    fastTrim = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("vsh")) {
    long v = localServer.arg("vsh").toInt();
    if (v < 0) v = 0;
    if (v > 255) v = 255;
    fastVsh = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("vsl")) {
    long v = localServer.arg("vsl").toInt();
    if (v < 0) v = 0;
    if (v > 255) v = 255;
    fastVsl = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("vgh")) {
    long v = localServer.arg("vgh").toInt();
    if (v < 0) v = 0;
    if (v > 255) v = 255;
    fastVgh = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("vcom")) {
    long v = localServer.arg("vcom").toInt();
    if (v < 0) v = 0;
    if (v > 255) v = 255;
    fastVcom = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("rp")) {
    long v = localServer.arg("rp").toInt();
    if (v < 0) v = 0;
    if (v > 3) v = 3;
    fastRp = (uint8_t)v;
    changed = true;
  }
  if (localServer.hasArg("fps")) {
    long v = localServer.arg("fps").toInt();
    if (v < 0) v = 0;
    if (v > 0x77) v = 0x77;
    fastFps = (uint8_t)v;
    changed = true;
  }

  if (changed && prefs.begin("trmnl", false)) {
    prefs.putString("f4_mode", fastMode);
    prefs.putBool("fast_inv", fastInvert);
    prefs.putUChar("f4_shake", fastShake);
    prefs.putUChar("f4_clear", fastClear);
    prefs.putUChar("f4_hold", fastHold);
    prefs.putUChar("f4_trim", fastTrim);
    prefs.putUChar("f4_rp", fastRp);
    prefs.putUChar("f4_fps", fastFps);
    prefs.putUChar("f4_vsh", fastVsh);
    prefs.putUChar("f4_vsl", fastVsl);
    prefs.putUChar("f4_vgh", fastVgh);
    prefs.putUChar("f4_vcom", fastVcom);
    prefs.end();
    Serial.printf("[FAST_CFG] mode=%s shake=%u clear=%u hold=%u rp=%u fps=0x%02X vsh=0x%02X vsl=0x%02X vgh=0x%02X vcom=0x%02X\n",
                  fastMode.c_str(), fastShake, fastClear, fastHold, fastRp, fastFps, fastVsh, fastVsl, fastVgh, fastVcom);
  }

  bool doRedraw = changed;
  if (localServer.hasArg("redraw")) {
    doRedraw = (localServer.arg("redraw").toInt() != 0);
  }
  bool redrawQueued = false;
  if (doRedraw && bwReady && currentHash.length() > 0) {
    localRedrawRequested = true;
    redrawQueued = true;
  }

  JsonDocument doc;
  doc["ok"] = true;
  doc["changed"] = changed;
  doc["redraw_queued"] = redrawQueued;
  doc["lut_version"] = "split-v4-e1";
  doc["fast_mode"] = fastMode;
  doc["fast_invert"] = fastInvert;
  doc["fast_shake"] = fastShake;
  doc["fast_clear"] = fastClear;
  doc["fast_hold"] = fastHold;
  doc["fast_trim"] = fastTrim;
  doc["fast_rp"] = fastRp;
  doc["fast_fps"] = fastFps;
  doc["fast_vsh"] = fastVsh;
  doc["fast_vsl"] = fastVsl;
  doc["fast_vgh"] = fastVgh;
  doc["fast_vcom"] = fastVcom;
  doc["last_draw_ms"] = lastDrawMs;
  String out;
  serializeJson(doc, out);
  localServer.send(200, "application/json", out);
#else
  localServer.send(200, "application/json", "{\"ok\":false,\"error\":\"not_3color_panel\"}");
#endif
}

void handleLocalPartialCfg() {
  if (!authorizeDeviceControl()) return;
#if defined(PANEL_IS_3COLOR)
  if (localServer.method() == HTTP_POST) {
    JsonDocument body;
    if (deserializeJson(body, localServer.arg("plain")) ||
        (!body["enabled"].isNull() && !body["enabled"].is<bool>()) ||
        (!body["white_frames"].isNull() && !body["white_frames"].is<int>()) ||
        (!body["black_frames"].isNull() && !body["black_frames"].is<int>()) ||
        (!body["full_interval_sec"].isNull() && !body["full_interval_sec"].is<int>()) ||
        (!body["focus_interval_sec"].isNull() && !body["focus_interval_sec"].is<int>())) {
      localServer.send(400, "application/json", "{\"error\":\"Некорректные параметры обновления\"}");
      return;
    }
    bool enabled = body["enabled"] | partialUpdatesEnabled;
    int whiteFrames = body["white_frames"] | int(partialWhiteFrames);
    int blackFrames = body["black_frames"] | int(partialBlackFrames);
    int cleanSec = body["full_interval_sec"] | int(partialCleanup.intervalSeconds());
    int focusSec = body["focus_interval_sec"] | int(focusRefreshIntervalSec);
    if ((enabled && fastMode != "color") || whiteFrames < 1 || whiteFrames > 80 ||
        blackFrames < 1 || blackFrames > 80 || cleanSec < 60 || cleanSec > 3600 || cleanSec % 60 != 0 ||
        !(focusSec == 5 || focusSec == 10 || focusSec == 15 || focusSec == 30 || focusSec == 60)) {
      localServer.send(400, "application/json", "{\"error\":\"Нужен mode=color, очистка 1–60 мин и таймер 5/10/15/30/60 с\"}");
      return;
    }
    bool needsClean = !enabled && partialUpdatesEnabled;
    if (!prefs.begin("trmnl", false)) {
      localServer.send(500, "application/json", "{\"error\":\"Не удалось открыть настройки NVS\"}");
      return;
    }
    bool saved = prefs.putUChar("clk_white", whiteFrames) == 1;
    saved = (prefs.putUChar("clk_black", blackFrames) == 1) && saved;
    saved = (prefs.putUInt("p_clean", cleanSec) == sizeof(uint32_t)) && saved;
    saved = (prefs.putUChar("p_focus", focusSec) == 1) && saved;
    saved = (prefs.putBool("clk_on", enabled) == 1) && saved;
    prefs.end();
    if (!saved) {
      localServer.send(500, "application/json", "{\"error\":\"Не удалось сохранить настройки обновления\"}");
      return;
    }
    partialUpdatesEnabled = enabled;
    partialWhiteFrames = whiteFrames;
    partialBlackFrames = blackFrames;
    // Смена интервала не переносит момент первого частичного изменения.
    partialCleanup.setIntervalSeconds(cleanSec);
    focusRefreshIntervalSec = focusSec;
    if (needsClean) { pendingRefreshMode = "full"; refreshRequested = true; }
    // В этом режиме сервер может обновлять часы каждую минуту.
    lastPollMs = millis() - pollIntervalMs;
  }
  JsonDocument doc;
  doc["enabled"] = partialUpdatesEnabled;
  doc["experimental"] = true;
  doc["persistent"] = true;
  doc["white_frames"] = partialWhiteFrames;
  doc["black_frames"] = partialBlackFrames;
  doc["partial_count"] = partialUpdateCount;
  doc["scope"] = "all";
  doc["page_switch_refresh"] = "full";
  doc["full_interval_sec"] = partialCleanup.intervalSeconds();
  doc["focus_interval_sec"] = focusRefreshIntervalSec;
  doc["cleanup_pending"] = partialCleanup.pending();
  doc["cleanup_in_sec"] = partialCleanup.secondsLeft(millis());
  String out;
  serializeJson(doc, out);
  localServer.send(200, "application/json", out);
#else
  localServer.send(400, "application/json", "{\"error\":\"Режим предназначен для HINK-E075A07\"}");
#endif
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
#if defined(PANEL_IS_3COLOR)
  Serial.println("[LUT] Split-Phase v4 E1 (±13V, fps=0x33, 2x clear anti-ghost)");
#endif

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

  const char *authHeaders[] = {"Authorization"};
  localServer.collectHeaders(authHeaders, 1);
  localServer.on("/account", HTTP_GET, handleAccountPage);
  localServer.on("/account", HTTP_POST, handleAccountSave);
  localServer.on("/status", HTTP_GET, handleLocalStatus);
  localServer.on("/refresh", HTTP_POST, handleLocalRefresh);
  localServer.on("/discover", HTTP_POST, handleLocalDiscover);
  localServer.on("/mode", HTTP_POST, handleLocalMode);
  localServer.on("/fast_cfg", HTTP_GET, handleLocalFastCfg);
  localServer.on("/clock_cfg", HTTP_GET, handleLocalPartialCfg);
  localServer.on("/clock_cfg", HTTP_POST, handleLocalPartialCfg);
  localServer.on("/partial_cfg", HTTP_GET, handleLocalPartialCfg);
  localServer.on("/partial_cfg", HTTP_POST, handleLocalPartialCfg);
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

#if defined(PANEL_IS_3COLOR)
  // Очистка через выбранный интервал после изменения содержимого, кроме часов.
  if (partialUpdatesEnabled && fastMode == "color" && frameBufferValid &&
      partialCleanup.due(millis())) {
    Serial.printf("[PARTIAL] Очистка: прошло %u с после изменения содержимого\n", (unsigned)partialCleanup.intervalSeconds());
    frameBufferValid = drawFrameBuffer(true);
    return;
  }
#endif

  if (WiFi.status() != WL_CONNECTED) {
    delay(3000);
    connectWiFi();
    if (WiFi.status() == WL_CONNECTED) {
      discoverServerUrl();
      setupOTA();
    }
    return;
  }

#if defined(PANEL_IS_3COLOR)
  if (localRedrawRequested) {
    localRedrawRequested = false;
    if (!frameBufferValid) {
      pendingRefreshMode = "full";
      refreshRequested = true;
    } else if (bwReady && currentHash.length() > 0) {
      frameBufferValid = drawFrameBuffer(fastMode == "color");
    }
    return;
  }
#endif

  if (refreshRequested) {
    refreshRequested = false;
    downloadAndDisplayFrame("", pendingRefreshMode);
    // Push не переносит heartbeat: иначе частые кадры таймера лишают сервер связи.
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
