#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

// Два существующих буфера: новый BW и прежний BW в неиспользуемой RED-плоскости.
// При настоящих красных пикселях прежний кадр отбрасывается и выполняется full.
class FrameDelta {
public:
  static constexpr size_t STRIPS = 8;
  static constexpr size_t STRIP_SIZE = 880 * 528 / 8 / STRIPS;
  static constexpr uint32_t CLEAN_INTERVAL_MS = 5UL * 60UL * 1000UL;

  void capture(uint8_t *const *current, uint8_t *const *spare) {
    for (size_t s = 0; s < STRIPS; ++s) memcpy(spare[s], current[s], STRIP_SIZE);
    previous_ = true;
  }
  void discardPrevious() { previous_ = false; }
  bool holdsPrevious() const { return previous_; }

  void receiveColor(uint8_t *const *spare, size_t offset, const uint8_t *data, size_t count) {
    if (previous_) {
      bool colored = false;
      for (size_t i = 0; i < count; ++i) colored |= data[i] != 0;
      if (!colored) return; // Пустая RED-плоскость сохраняет прежний BW.
      for (size_t s = 0; s < STRIPS; ++s) memset(spare[s], 0, STRIP_SIZE);
      previous_ = false;
    }
    while (count) {
      size_t strip = offset / STRIP_SIZE, inStrip = offset % STRIP_SIZE;
      size_t take = STRIP_SIZE - inStrip;
      if (take > count) take = count;
      memcpy(spare[strip] + inStrip, data, take);
      offset += take; data += take; count -= take;
    }
  }

  static bool onlyClockChanges(uint8_t *const *oldFrame, uint8_t *const *newFrame, bool dashboard) {
    for (size_t s = 0; s < STRIPS; ++s) {
      for (size_t i = 0; i < STRIP_SIZE; ++i) {
        if (oldFrame[s][i] == newFrame[s][i]) continue;
        size_t pos = s * STRIP_SIZE + i, y = pos / 110, xByte = pos % 110;
        bool header = y >= 12 && y < 52 && xByte >= 95 && xByte < 108;
        bool large = dashboard && y >= 72 && y < 172 && xByte >= 3 && xByte < 41;
        if (!header && !large) return false;
      }
    }
    return true;
  }
  static uint8_t ramByte(uint8_t ink) { return uint8_t(~ink); }

  // Mode 2: 0x26=old, 0x24=new, 1=белый. Неизменные B->B/W->W нейтральны.
  // Формат LUT: SSD1677 Rev 1.0, разделы 6.5–6.7.
  static void makeLut(uint8_t (&lut)[105], uint8_t whiteFrames, uint8_t blackFrames) {
    memset(lut, 0, sizeof(lut));
    lut[10] = 0x80; // B->W: VSL в фазе A.
    lut[20] = 0x10; // W->B: VSH1 в фазе B.
    lut[50] = whiteFrames;
    lut[51] = blackFrames;
    for (size_t i = 100; i < 105; ++i) lut[i] = 0x22;
  }
private:
  bool previous_ = false;
};

// Отсчёт начинается с первого частичного изменения содержимого после full.
// Часы не ставят отметку и не сдвигают уже запущенный срок очистки.
class PartialCleanup {
public:
  void setIntervalSeconds(uint32_t seconds) { intervalMs_ = seconds * 1000UL; }
  uint32_t intervalSeconds() const { return intervalMs_ / 1000UL; }
  void afterPartial(uint32_t now, bool clocksOnly) {
    if (!clocksOnly && !pending_) { pending_ = true; firstContentChangeMs_ = now; }
  }
  void afterFull() { pending_ = false; }
  bool pending() const { return pending_; }
  bool due(uint32_t now) const {
    return pending_ && uint32_t(now - firstContentChangeMs_) >= intervalMs_;
  }
  uint32_t secondsLeft(uint32_t now) const {
    if (!pending_ || due(now)) return 0;
    return (intervalMs_ - uint32_t(now - firstContentChangeMs_) + 999) / 1000;
  }
private:
  bool pending_ = false;
  uint32_t firstContentChangeMs_ = 0;
  uint32_t intervalMs_ = FrameDelta::CLEAN_INTERVAL_MS;
};
