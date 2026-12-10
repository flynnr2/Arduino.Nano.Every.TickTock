#pragma once
#include <stdint.h>

// Each association is checked separately. The streak checks continuity, not
// the choice of UTC second for the first pair.
class PpsUtcAssociation {
 public:
  void reset() { consecutive_ = 0; }

  bool observe(uint32_t seq, uint32_t tick, uint32_t utc, uint32_t ms,
               uint32_t nominalHz) {
    const uint32_t interval = tick - tick_;
    const uint32_t tolerance = nominalHz / 100U;
    const bool follows = consecutive_ && seq - seq_ == 1U && utc - utc_ == 1U &&
                         ms - ms_ <= 1500U &&
                         interval >= nominalHz - tolerance && interval <= nominalHz + tolerance;
    consecutive_ = follows ? (consecutive_ < 3U ? consecutive_ + 1U : 3U) : 1U;
    seq_ = seq;
    tick_ = tick;
    utc_ = utc;
    ms_ = ms;
    return consecutive_ == 3U;
  }

 private:
  uint32_t seq_ = 0, tick_ = 0, utc_ = 0, ms_ = 0;
  uint8_t consecutive_ = 0;
};
