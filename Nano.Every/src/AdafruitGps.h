#pragma once
#include "GnssController.h"
#include "BufferDiagnosticsConfig.h"

// Non-blocking PMTK/NMEA control of the MT3339 breakout. The caller owns UART.
class AdafruitGps {
 public:
  enum class State : uint8_t {
    Disabled, Identify, Set, Readback, Ready, Failed, SwitchBaud, VerifyBaud, Recover
  };
  enum class Error : uint8_t {
    None, NoProfile, Identity, Timeout, Nak, Readback, InvalidSettings,
    BaudDiscovery, BaudVerification, TxStalled, ReceiverRestart, ReceiverSilent
  };
  void begin(const GnssSettings& settings,uint32_t now);
  // txIdle includes the UART software queue and hardware shift register.
  void service(uint32_t now,bool txIdle);
  void ingest(uint8_t byte,uint32_t now);
  bool takeTxByte(uint8_t& byte);
  bool hasTx() const { return txPos_<txLen_; }
  bool qualified(uint32_t now) const;
  uint16_t failureMask(uint32_t now) const;
  void readObservations(uint32_t now,ReferenceObservations& out) const;
  uint32_t baud() const;
  State state() const { return state_; }
  Error error() const { return state_==State::Disabled ? Error::NoProfile : error_; }
  uint32_t badFrames() const { return badFrames_; }
  uint8_t rxHighWater() const {
#if ENABLE_BUFFER_DIAGNOSTICS
    return rxPeak_;
#else
    return 0;
#endif
  }
  enum class UtcEvent : uint8_t { None, Invalid, WholeSecond };
  UtcEvent takeUtcEvent(uint32_t& second) {
    const UtcEvent event = utcEvent_;
    utcEvent_ = UtcEvent::None;
    second = lastEpoch_;
    return event;
  }
  uint32_t invalidRmc() const { return rmcInvalid_; }
  const char* model() const { return "Adafruit-compatible PMTK"; }
 private:
  State state_=State::Disabled;
  // Match the all-zero static initialization used by the shared receiver.
  Error error_=Error::None;
  enum class Command : uint8_t { Release, Baud, SetOutput, ReadOutput, SetInterval };
  Command command_=Command::Release;
  uint8_t baudIndex_=0,retries_=0,rescans_=0,rxLen_=0,txLen_=0,txPos_=0;
#if ENABLE_BUFFER_DIAGNOSTICS
  uint8_t rxPeak_=0;
#endif
  char rx_[128]{};
  const char* tx_=nullptr;
  uint32_t deadline_=0,lastByte_=0,lastEpoch_=0,lastValid_=0,badFrames_=0;
  uint32_t stepMagnitude_=0,rmcInvalid_=0;
  uint8_t rmcStatus_=0;
  RmcParseOutcome rmcParse_=RmcParseOutcome::None;
  uint8_t stepFlags_=0;
  bool collecting_=false,seen_=false,advanced_=false,valid_=false;
  UtcEvent utcEvent_ = UtcEvent::None;
  bool hasRmcHeader() const;
  void rejectFrame();
  void request(Command cmd,uint32_t now);
  void recover(Error error,uint32_t now);
  void rescan(Error error,uint32_t now);
  void fail(Error error);
  void received(uint32_t now);
  void receiveRmc(uint32_t now);
};
