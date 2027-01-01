#pragma once
#include <stddef.h>
#include <stdint.h>
#include "ReferenceDiagnostics.h"
#include "GnssTarget.h"
#include "BufferDiagnosticsConfig.h"

// Hardware-independent UBX driver. No allocation, sleeps, flash writes or UART
// ownership inside the protocol engine; the foreground adapter supplies bytes.
struct GnssSettings {
  uint8_t profile; // 0 none, 1 M8T, 2 F10T, 3 M10S, 4 F9T, 5 Adafruit, 6 M8Q
  uint8_t timingMode; // 0 navigation, 1 survey-in, 2 fixed ECEF
  uint32_t surveySeconds, accuracyCm;
  int32_t xCm, yCm, zCm;
};
class GnssController {
 public:
  enum class State : uint8_t { Disabled, Identify, Set, Readback, Ready, Failed };
  enum class Error : uint8_t { None, NoProfile, Identity, Timeout, Nak, Readback, InvalidSettings };
  void begin(const GnssSettings& settings, uint32_t now);
  void service(uint32_t now);
  void ingest(uint8_t byte, uint32_t now);
  // Includes an initial sync byte and every payload/checksum byte.
  bool receivingUbx() const { return rxState_!=0; }
  bool takeTxByte(uint8_t& byte);
  bool hasTx() const { return txPos_ < txLen_; }
  bool qualified(uint32_t now) const;
  uint16_t failureMask(uint32_t now) const;
  void readObservations(uint32_t now,ReferenceObservations& out) const;
  uint32_t baud() const;
  State state() const { return state_; }
  Error error() const { return state_==State::Disabled ? Error::NoProfile : error_; }
  uint32_t badFrames() const { return badFrames_; }
  const char* model() const;
  uint16_t rxHighWater() const {
#if ENABLE_BUFFER_DIAGNOSTICS
    return rxPeak_;
#else
    return 0;
#endif
  }
  uint8_t txHighWater() const {
#if ENABLE_BUFFER_DIAGNOSTICS
    return txPeak_;
#else
    return 0;
#endif
  }
 private:
  // A dedicated model builds only the matching UBX commissioning path.
  uint8_t targetProfile() const {
#if GNSS_TARGET == GNSS_TARGET_ALL
    return settings_.profile;
#else
    return GNSS_TARGET;
#endif
  }
  bool usesM8Config() const {
    return targetProfile() == GNSS_TARGET_NEO_M8T || targetProfile() == GNSS_TARGET_MAX_M8Q;
  }
  bool surveyActive() const {
    return gnssSupportsSurveyAndFixed(targetProfile()) && settings_.timingMode == 1;
  }
  bool identifyM8Q();
  bool protocol15_=false;
  GnssSettings settings_{};
  State state_=State::Disabled;
  // Keep the static receiver entirely zero-initialized; otherwise AVR stores
  // a flash initializer for its buffers too. Disabled still reports NoProfile.
  Error error_=Error::None;
  uint8_t baudIndex_=0, step_=0, retries_=0, monitor_=0;
  uint8_t rxState_=0, cls_=0, id_=0, ckA_=0, ckB_=0;
  uint16_t rxLen_=0, rxPos_=0;
#if ENABLE_BUFFER_DIAGNOSTICS
  uint16_t rxPeak_=0;
  uint8_t txPeak_=0;
#endif
  uint8_t rx_[384]{};
  uint8_t tx_[64]{};
  uint8_t port_[20]{};
  bool portPrepared_=false;
  uint8_t txLen_=0, txPos_=0;
  uint32_t deadline_=0, lastByte_=0, nextMonitor_=0, badFrames_=0;
  uint32_t pvtMs_=0, tpMs_=0, svinMs_=0, pvtTow_=0, tpTow_=0, svinTow_=0;
  bool pvtSeen_=false, tpSeen_=false, svinSeen_=false;
  bool pvtValid_=false, tpValid_=false, svinValid_=false;
  bool pvtAdvanced_=false, tpAdvanced_=false;
  void frame(uint8_t cls, uint8_t id, const uint8_t* payload, uint8_t len);
  void request(uint32_t now);
  void received(uint32_t now);
  void advance(uint32_t now);
  bool config(uint8_t& id, uint8_t* payload, uint8_t& len) const;
  bool valset(uint8_t* payload, uint8_t& len) const;
};

class ReferenceSelector {
 public:
  void begin(bool external, uint32_t now) { raw_=selected_=external; stable_=false; since_=now; ++generation_; }
  void observe(bool external, uint32_t now) {
    if (external!=raw_) { raw_=external; since_=now; stable_=false; ++generation_; }
    if (!stable_ && uint32_t(now-since_)>=30) { selected_=raw_; stable_=true; ++generation_; }
  }
  bool stable() const { return stable_; }
  bool external() const { return selected_; }
  uint32_t generation() const { return generation_; }
 private:
  bool raw_=false, selected_=false, stable_=false;
  uint32_t since_=0, generation_=0;
};
