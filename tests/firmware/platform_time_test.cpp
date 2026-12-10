#include <cassert>
#include <cstdint>
#include <iostream>
#include <limits>
#include <vector>
#include "PlatformTime.h"

static uint64_t captureTicks;
static uint32_t coreMicros;
static unsigned captureReads = 0, microsReads = 0, millisReads = 0;

uint64_t tcb0NowCoherent64() { ++captureReads; return captureTicks; }
uint32_t micros() { ++microsReads; return coreMicros; }
uint32_t millis() { ++millisReads; return 0; }
void delay(uint32_t) { assert(false); }

// Independent exact rational oracle: host 128-bit math safely holds the
// multiplication even at the maximum 64-bit capture uptime.
static uint32_t oracle(uint64_t ticks) {
  return uint32_t((static_cast<unsigned __int128>(ticks) * 1000000U) / MAIN_CLOCK_HZ);
}

static void checkConversion(uint64_t ticks) {
  captureTicks = ticks;
  const unsigned before = captureReads;
  assert(platformMicros() == oracle(ticks));
  assert(captureReads == before + 1);
  assert(microsReads == 0 && millisReads == 0);
}

int main() {
#if USE_ARDUINO_TIMEBASE
  // The Arduino branch must pass through core micros, without reading the
  // capture clock or substituting the millisecond timer.
  for (uint32_t value : {0U, 1U, 999U, 1000U, UINT32_MAX - 1U, UINT32_MAX, 0U, 12345U}) {
    coreMicros = value;
    captureTicks = UINT64_MAX;
    const unsigned before = microsReads;
    assert(platformMicros() == value);
    assert(microsReads == before + 1 && captureReads == 0 && millisReads == 0);
  }
#else
  // The disabled production core clock remains frozen, while capture ticks
  // drive both integer-MHz and fractional-MHz conversion.
  coreMicros = 0;
  const uint64_t hz = MAIN_CLOCK_HZ;
  const uint64_t maxTicks = std::numeric_limits<uint64_t>::max();
  const std::vector<uint64_t> values = {
    0, 1, 15, 16, 19, 20, hz - 1, hz, hz + 1,
    maxTicks / 1000000U - 1, maxTicks / 1000000U + 1,
    maxTicks / 2, maxTicks - hz, maxTicks - 1, maxTicks,
  };
  for (uint64_t ticks : values) checkConversion(ticks);

  // Cross the 32-bit captured-tick wrap with the extended high bits retained,
  // then the distinct 32-bit microsecond wrap. A narrowed tick counter would
  // incorrectly jump backwards at the first boundary.
  const uint64_t centers[] = {
    uint64_t(1) << 32,
    uint64_t((static_cast<unsigned __int128>(uint64_t(1) << 32) * hz) / 1000000U),
  };
  for (uint64_t center : centers) {
    uint32_t previous = oracle(center - 128);
    for (uint64_t ticks = center - 128; ticks <= center + 128; ++ticks) {
      checkConversion(ticks);
      const uint32_t current = platformMicros();
      assert(uint32_t(current - previous) <= 1U);
      previous = current;
    }
  }

  // Wide, reproducible uptime samples catch intermediate multiply overflow,
  // quotient/remainder rounding, and fractional-clock truncation errors.
  uint64_t ticks = 0x98fedcba76543210ULL;
  for (unsigned i = 0; i < 2000; ++i) {
    ticks = ticks * 6364136223846793005ULL + 1442695040888963407ULL;
    checkConversion(ticks);
  }
#endif
  std::cout << "platform microseconds passed: " << MAIN_CLOCK_HZ
            << " Hz, Arduino timebase=" << USE_ARDUINO_TIMEBASE << '\n';
}
