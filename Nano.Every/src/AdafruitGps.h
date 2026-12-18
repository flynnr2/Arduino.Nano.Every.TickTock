#pragma once
#include "GnssController.h"
#include "RmcReceiver.h"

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
  void readObservations(uint32_t now,ReferenceObservations& out) const {
    rmc_.readObservations(now,out);
  }
  uint32_t baud() const;
  State state() const { return state_; }
  Error error() const { return state_==State::Disabled ? Error::NoProfile : error_; }
  RmcReceiver& rmc() { return rmc_; }
  const RmcReceiver& rmc() const { return rmc_; }
  uint32_t badFrames() const { return rmc_.badFrames(); }
  uint8_t rxHighWater() const { return rmc_.rxHighWater(); }
  using RmcFrame = RmcReceiver::RmcFrame;
  bool takeRmcFrame(RmcFrame& frame) { return rmc_.takeRmcFrame(frame); }
  bool takeStreamFault() { return rmc_.takeStreamFault(); }
  void acceptRmc(uint32_t second,uint32_t now,bool advancing) { rmc_.acceptRmc(second,now,advancing); }
  void rejectRmc() { rmc_.rejectRmc(); }
  void resetRmc() { rmc_.resetRmc(); }
  uint32_t invalidRmc() const { return rmc_.invalidRmc(); }
  uint8_t rxEvidence() const { return rmc_.rxEvidence(); }
  void clearRxEvidence() { rmc_.clearRxEvidence(); }
  const char* model() const { return "Adafruit-compatible PMTK"; }
 private:
  State state_=State::Disabled;
  // Match the all-zero static initialization used by the shared receiver.
  Error error_=Error::None;
  enum class Command : uint8_t { Release, Baud, SetOutput, ReadOutput, SetInterval };
  Command command_=Command::Release;
  uint8_t baudIndex_=0,retries_=0,rescans_=0,txLen_=0,txPos_=0;
  const char* tx_=nullptr;
  uint32_t deadline_=0;
  RmcReceiver rmc_;
  void request(Command cmd,uint32_t now);
  void recover(Error error,uint32_t now);
  void rescan(Error error,uint32_t now);
  void fail(Error error);
  void received(uint32_t now);
};
