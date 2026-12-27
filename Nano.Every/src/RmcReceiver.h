#pragma once

#include "BufferDiagnosticsConfig.h"
#include "GnssTarget.h"
#include "ReferenceDiagnostics.h"
#if ENABLE_RMC_STATS
#include "DiagnosticEventQueue.h"
#endif

// Shared NMEA framing and RMC observations. The caller owns the UART, decides
// when to monitor RMC, and accepts trusted epochs after pulse association.
class RmcReceiver {
 public:
  struct RmcFrame {
    uint32_t second, fraction; // UTC epoch and normalized millionths.
    uint8_t status;
    RmcParseOutcome parse;
    bool timestampValid;

    bool timestampKnown() const { return timestampValid; }
    bool wholeActive() const { return timestampKnown() && status == 'A' && !fraction; }
  };

  // Returns true for a complete checksum-valid NMEA sentence. A monitored
  // RMC also leaves an observation and may tokenize the sentence in place.
  bool ingest(uint8_t byte,uint32_t now,bool monitorRmc);
  void service(uint32_t now,bool monitorRmc);
  bool collecting() const { return collecting_; }
  bool hasRmcHeader() const;
  const char* sentence() const { return rx_; }
  void clearFrame() { collecting_=false;rxLen_=0; }
  void interruptFrame(bool monitorRmc);
  void resetContext();
  // Receiver reconfiguration preserves the boot-lifetime buffer peak.
  void reset();

  bool takeRmcFrame(RmcFrame& frame);
  bool takeStreamFault();
  void acceptRmc(uint32_t second,uint32_t now,bool advancing);
  void rejectRmc() { advanced_=false; }
  void resetRmc() { seen_=valid_=advanced_=false; }
  bool qualified(uint32_t now) const;
  uint16_t navigationFailureMask(uint32_t now) const;
  void readObservations(uint32_t now,ReferenceObservations& out) const;
  uint32_t invalidRmc() const { return rmcInvalid_; }
  uint32_t badFrames() const { return badFrames_; }
  uint8_t rxEvidence() const { return rxEvidence_; }
  void clearRxEvidence() { rxEvidence_=0; }
  uint8_t rxHighWater() const {
#if ENABLE_BUFFER_DIAGNOSTICS
    return rxPeak_;
#else
    return 0;
#endif
  }

 private:
  uint32_t lastByte_=0,lastEpoch_=0,lastValid_=0,badFrames_=0;
  uint32_t stepMagnitude_=0,rmcInvalid_=0,observedSecond_=0,observedFraction_=0;
  uint8_t rxLen_=0,rmcStatus_=0,stepFlags_=0,rxEvidence_=0;
#if ENABLE_BUFFER_DIAGNOSTICS
  uint8_t rxPeak_=0;
#endif
  RmcParseOutcome rmcParse_=RmcParseOutcome::None;
  bool collecting_=false,seen_=false,advanced_=false,valid_=false;
  bool observed_=false,frameReady_=false,streamFault_=false,timestampValid_=false;
  // Keep the small state within AVR's short load/store displacement range.
  char rx_[128]{};
  void rejectFrame(bool monitorRmc);
  void flagMalformedRmc(bool monitorRmc);
  void receiveRmc();

#if ENABLE_RMC_STATS
 public:
  // Boot totals and unsent records survive receiver reconfiguration.
  struct Fraction {
    uint32_t fractionUs, utc, ordinal;
    uint8_t status;
  };
  uint32_t rmcSeen=0, fracSeen=0;
  DiagnosticEventQueue<Fraction,3> fractions;
#endif
};
