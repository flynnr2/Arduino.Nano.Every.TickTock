#pragma once
#include <stdint.h>
// Canonical phase 0 opens the beam; phase 1 blocks it. This convention keeps
// edge0-edge1 and edge2-edge3 as open intervals for either electrical polarity.
constexpr bool opticalEdgeRising(bool blockedHigh, uint8_t phase) {
  return phase ? blockedHigh : !blockedHigh;
}
