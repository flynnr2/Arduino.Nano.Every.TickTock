#pragma once

#include <stdint.h>

#include "BufferDiagnosticsConfig.h"

// Share queue bookkeeping across snapshot types. AVR LTO would otherwise
// specialize the same saturation/wrap logic for each static producer queue.
struct DiagnosticQueueState {
  uint32_t lost = 0;
  uint8_t head = 0, count = 0;
#if ENABLE_BUFFER_DIAGNOSTICS
  uint8_t peak = 0;
#endif
#ifdef __AVR__
  __attribute__((noinline, noclone))
#endif
  uint8_t append(uint8_t capacity) {
    if (count == capacity) {
      if (lost != UINT32_MAX) ++lost;
      return UINT8_MAX;
    }
    uint16_t tail = uint16_t(head) + count;
    if (tail >= capacity) tail -= capacity;
    ++count;
#if ENABLE_BUFFER_DIAGNOSTICS
    if (count > peak) peak = count;
#endif
    return uint8_t(tail);
  }
#ifdef __AVR__
  __attribute__((noinline, noclone))
#endif
  void pop(uint8_t capacity) {
    if (!count) return;
    if (++head == capacity) head = 0;
    --count;
  }
};

// Foreground-only, fixed-size history. Keep the oldest unsent evidence when
// full; producers still advance their event sequence for rejected snapshots.
// Loss is cumulative and saturating, independent of serial retry attempts.
template <typename T, uint8_t Capacity>
class DiagnosticEventQueue {
 public:
  static_assert(Capacity > 0, "Diagnostic event queue needs storage");

  bool push(const T& event) {
    T* slot = append();
    if (!slot) return false;
    *slot = event;
    return true;
  }
  // The caller must populate every field before returning to the foreground
  // event service. This avoids a second whole-snapshot copy on the AVR.
  T* append() {
    const uint8_t tail = state_.append(Capacity);
    return tail == UINT8_MAX ? nullptr : &events_[tail];
  }
  const T* front() const { return state_.count ? &events_[state_.head] : nullptr; }
  void pop() { state_.pop(Capacity); }
  uint32_t lost() const { return state_.lost; }
  uint8_t highWater() const {
#if ENABLE_BUFFER_DIAGNOSTICS
    return state_.peak;
#else
    return 0;
#endif
  }

 private:
  T events_[Capacity]{};
  DiagnosticQueueState state_;
};
