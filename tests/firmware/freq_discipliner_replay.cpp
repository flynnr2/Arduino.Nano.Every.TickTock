#include <iostream>
#include "FreqDiscipliner.h"
int main() {
  FreqDiscipliner f;
  f.reset(16000000);
  unsigned lock_count, unlock_count;
  if (!(std::cin >> Tunables::ppsBlendLoPpm >> Tunables::ppsBlendHiPpm
                 >> Tunables::ppsLockRppm >> Tunables::ppsLockMadTicks
                 >> Tunables::ppsUnlockRppm >> Tunables::ppsUnlockMadTicks
                 >> lock_count >> unlock_count >> Tunables::ppsHoldoverMs
                 >> Tunables::ppsAcquireMinMs)) return 1;
  Tunables::ppsLockCount = lock_count;
  Tunables::ppsUnlockCount = unlock_count;

  unsigned reset, cls, valid, ticks, ms, anomaly, fast, slow;
  while (std::cin >> reset >> cls >> valid >> ticks >> ms >> anomaly >> fast >> slow) {
    Tunables::ppsFastShift = fast;
    Tunables::ppsSlowShift = slow;
    if (reset) f.reset(ticks);
    else f.observe((PpsValidator::SampleClass)cls, valid, ticks, ms, anomaly);
    std::cout << (unsigned)f.state() << ' ' << f.fast() << ' ' << f.slow() << ' '
      << f.applied() << ' ' << f.rPpm() << ' ' << (unsigned)f.lockStreak() << ' '
      << (unsigned)f.unlockStreak() << ' ' << (unsigned)f.transitionStreak() << ' '
      << f.holdoverAgeMs() << ' ' << f.lastGoodSlow() << ' ' << f.madTicks();
    std::cout << '\n';
  }
}
