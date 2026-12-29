#include "../firmware/include/frame_delta.h"
#include <assert.h>
#include <stdio.h>

int main() {
  static uint8_t current[FrameDelta::STRIPS][FrameDelta::STRIP_SIZE];
  static uint8_t previous[FrameDelta::STRIPS][FrameDelta::STRIP_SIZE];
  uint8_t *newStrips[8], *oldStrips[8];
  for (size_t s = 0; s < 8; ++s) { newStrips[s] = current[s]; oldStrips[s] = previous[s]; }
  FrameDelta delta;
  memset(current, 0xA5, sizeof(current));
  delta.capture(newStrips, oldStrips);
  memset(current, 0x5A, sizeof(current));
  uint8_t zeros[256] = {};
  for (size_t pos = 0; pos < sizeof(previous); pos += sizeof(zeros)) {
    size_t count = sizeof(previous) - pos;
    if (count > sizeof(zeros)) count = sizeof(zeros);
    delta.receiveColor(oldStrips, pos, zeros, count);
  }
  assert(delta.holdsPrevious());
  for (auto &strip : previous) for (auto byte : strip) assert(byte == 0xA5);
  uint8_t color[] = {0x80, 0, 0x01};
  delta.receiveColor(oldStrips, FrameDelta::STRIP_SIZE - 1, color, sizeof(color));
  assert(!delta.holdsPrevious());
  assert(previous[0][FrameDelta::STRIP_SIZE - 1] == 0x80 && previous[1][1] == 1);
  assert(previous[0][0] == 0 && previous[7][FrameDelta::STRIP_SIZE - 1] == 0);
  // Все пары байтов проверяют четыре перехода и нейтральность каждого равного бита.
  for (int oldInk = 0; oldInk < 256; ++oldInk) for (int newInk = 0; newInk < 256; ++newInk) {
    uint8_t oldRam = FrameDelta::ramByte(oldInk), newRam = FrameDelta::ramByte(newInk);
    for (int mask = 1; mask < 256; mask <<= 1) {
      int lut = ((oldRam & mask) ? 2 : 0) | ((newRam & mask) ? 1 : 0);
      if ((oldInk & mask) == (newInk & mask)) assert(lut == 0 || lut == 3);
      else assert(lut == ((oldInk & mask) ? 1 : 2));
    }
  }
  memset(current, 0, sizeof(current)); memset(previous, 0, sizeof(previous));
  current[0][20 * 110 + 100] = 0x80;
  assert(FrameDelta::onlyClockChanges(oldStrips, newStrips, false));
  size_t large = 100 * 110 + 10;
  current[large / FrameDelta::STRIP_SIZE][large % FrameDelta::STRIP_SIZE] = 1;
  assert(FrameDelta::onlyClockChanges(oldStrips, newStrips, true));
  assert(!FrameDelta::onlyClockChanges(oldStrips, newStrips, false));
  current[7][FrameDelta::STRIP_SIZE - 1] = 1;
  assert(!FrameDelta::onlyClockChanges(oldStrips, newStrips, true));
  PartialCleanup cleanup;
  cleanup.afterPartial(100, true);
  assert(!cleanup.pending() && !cleanup.due(1800000));
  cleanup.afterPartial(200, false);
  assert(cleanup.secondsLeft(200) == 300);
  cleanup.afterPartial(100000, false);
  cleanup.afterPartial(200000, true);
  assert(cleanup.pending() && !cleanup.due(300199) && cleanup.due(300200));
  assert(cleanup.secondsLeft(300199) == 1 && cleanup.secondsLeft(300200) == 0);
  cleanup.afterFull();
  assert(!cleanup.pending() && !cleanup.due(2000000));
  // Переполнение millis() не нарушает 5-минутный срок.
  uint32_t start = 0xFFFFFF00u;
  cleanup.afterPartial(start, false);
  assert(!cleanup.due(start + 299999u) && cleanup.due(start + 300000u));
  // Настройка интервала сохраняет исходный момент изменения, включая просроченный срок.
  cleanup.afterFull();
  cleanup.afterPartial(1000, false);
  cleanup.setIntervalSeconds(600);
  assert(cleanup.intervalSeconds() == 600 && cleanup.secondsLeft(301000) == 300);
  assert(!cleanup.due(600999) && cleanup.due(601000));
  cleanup.setIntervalSeconds(60);
  assert(cleanup.due(61000) && cleanup.secondsLeft(61000) == 0);
  cleanup.afterFull();
  assert(!cleanup.pending() && cleanup.intervalSeconds() == 60);
  uint8_t lut[105]; FrameDelta::makeLut(lut, 80, 24);
  for (int i = 0; i < 10; ++i) assert(lut[i] == 0 && lut[30 + i] == 0 && lut[40 + i] == 0);
  assert(lut[10] == 0x80 && lut[20] == 0x10 && lut[50] == 80 && lut[51] == 24);
  puts("FrameDelta: RAM, все переходы пикселей, часы и условная очистка проверены");
}
