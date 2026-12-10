#pragma once

#include "Config.h"

namespace StackCanary {
#if ENABLE_STACK_CANARY_STS
void paintBeforeSetup();
void reportAfterLoop();
#else
inline void paintBeforeSetup() {}
inline void reportAfterLoop() {}
#endif
}
