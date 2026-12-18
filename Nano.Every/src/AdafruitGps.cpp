#include "AdafruitGps.h"
#if GNSS_HAS_PMTK
#include <string.h>

namespace {
// PMTK A11 lists these NMEA rates. Probe the final and factory rates first.
constexpr uint32_t baudRates[] = {38400, 9600, 115200, 57600, 19200, 4800, 14400};
constexpr uint32_t commandTimeoutMs = 1200;
constexpr uint32_t baudSettleMs = 100;
constexpr uint32_t rmcTimeoutMs = 4000;
constexpr uint8_t probeAttempts = 2;
constexpr uint8_t configAttempts = 3;
constexpr uint8_t maxRescans = 2;

struct PmtkFrame {
  const char* wire;
  uint8_t length;
};

template <size_t Size>
constexpr PmtkFrame pmtkFrame(const char (&wire)[Size]) {
  return {wire, Size - 1U};
}

// MT3339 PMTK A11 documents 19 output-rate fields, but the bench-tested
// Adafruit receiver returns 22: the same 19 rates plus three zero fields.
// Do not assume the older document describes every receiver firmware layout.
// Accept only these two bounded layouts, validating all rates and requiring
// the extension to remain disabled; extra fields are not blindly ignored.
bool outputRatesMatch(const char* p) {
  for(uint8_t i=0;i<22;++i) {
    const char expected=i==1 || (ENABLE_GNSS_DIAGNOSTICS && i==4) ? '1' :
                        ENABLE_GNSS_DIAGNOSTICS && i==5 ? '5' : '0';
    if(*p++!=expected)return false;
    if(!*p)return i==18 || i==21;
    if(*p++!=',')return false;
  }
  return false;
}
}
uint32_t AdafruitGps::baud() const { return baudRates[baudIndex_]; }

void AdafruitGps::begin(const GnssSettings& settings,uint32_t now) {
  baudIndex_=retries_=rescans_=txLen_=txPos_=0;
  rmc_.reset();
  error_=Error::None;
  state_=State::Identify;
  if(!settings.profile) { state_=State::Disabled; return; }
  if(settings.profile!=GNSS_TARGET_ADAFRUIT || settings.timingMode!=0) { fail(Error::InvalidSettings);return; }
  request(Command::Release,now);
}
void AdafruitGps::request(Command cmd,uint32_t now) {
  // Store the exact wire frames in Command order. The receiver tests derive
  // checksums independently and verify each command's bytes and baud.
  static constexpr PmtkFrame frames[] = {
    pmtkFrame("$PMTK605*31\r\n"),
    pmtkFrame("$PMTK251,38400*27\r\n"),
#if ENABLE_GNSS_DIAGNOSTICS
    pmtkFrame("$PMTK314,0,1,0,0,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0*2D\r\n"),
#else
    pmtkFrame("$PMTK314,0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0*29\r\n"),
#endif
    pmtkFrame("$PMTK414*33\r\n"),
    pmtkFrame("$PMTK220,1000*1F\r\n"),
  };
  static_assert(sizeof(frames) / sizeof(frames[0]) == uint8_t(Command::SetInterval) + 1U,
                "Each PMTK command requires an exact wire frame");
  command_=cmd;
  const auto& frame = frames[uint8_t(cmd)];
  tx_=frame.wire;txLen_=frame.length;txPos_=0;deadline_=now+commandTimeoutMs;
}
bool AdafruitGps::takeTxByte(uint8_t& b) { if(!hasTx())return false;b=tx_[txPos_++];return true; }
void AdafruitGps::fail(Error error) {
  error_=error;
  state_=State::Failed;
  txPos_=txLen_;
}
void AdafruitGps::recover(Error error,uint32_t now) {
  error_=error;
  state_=State::Recover;
  // A detected reboot invalidates the pending settings and UTC context.
  txPos_=txLen_;
  rmc_.resetContext();
  deadline_=now+commandTimeoutMs;
}
void AdafruitGps::rescan(Error error,uint32_t now) {
  if(rescans_==maxRescans) { fail(error);return; }
  ++rescans_;
  error_=error;
  baudIndex_=retries_=0;
  rmc_.clearFrame();
  state_=State::Identify;
  request(Command::Release,now);
}
void AdafruitGps::service(uint32_t now,bool txIdle) {
  rmc_.service(now,state_==State::Ready);
  if(state_==State::Failed || state_==State::Disabled)return;
  if(state_==State::SwitchBaud && !hasTx() && txIdle) {
    // PMTK251 can take effect before its ACK arrives. Require a new release
    // reply at the target rate after the last stop bit has left the host.
    baudIndex_=retries_=txPos_=txLen_=0;
    rmc_.clearFrame();
    state_=State::VerifyBaud;
    deadline_=now+baudSettleMs;
    return;
  }
  if(state_==State::Recover && txIdle) { rescan(error_,now);return; }
  if(int32_t(now-deadline_)<0)return;
  if(state_==State::Ready) { recover(Error::ReceiverSilent,now);return; }
  if(state_==State::VerifyBaud && !txLen_) { request(Command::Release,now);return; }
  if(hasTx() || !txIdle) { fail(Error::TxStalled);return; }
  const uint8_t attempts=command_==Command::Release ? probeAttempts : configAttempts;
  if(++retries_<attempts) { request(command_,now);return; }

  if(state_==State::Identify) {
    if(baudIndex_+1U==sizeof(baudRates)/sizeof(baudRates[0])) {
      fail(error_==Error::None ? Error::BaudDiscovery : error_);
      return;
    }
    ++baudIndex_;
    retries_=0;
    rmc_.clearFrame();
    request(Command::Release,now);
  } else {
    rescan(state_==State::VerifyBaud ? Error::BaudVerification : Error::Timeout,now);
  }
}
void AdafruitGps::ingest(uint8_t byte,uint32_t now) {
  if (rmc_.ingest(byte,now,state_==State::Ready)) received(now);
}

void AdafruitGps::received(uint32_t now) {
  const char* sentence=rmc_.sentence();
  if(state_==State::Ready || state_==State::Set || state_==State::Readback) {
    if(!strcmp(sentence,"PMTK010,001")) { recover(Error::ReceiverRestart,now);return; }
  }
  if(state_==State::Ready) {
    if (rmc_.hasRmcHeader()) deadline_=now+rmcTimeoutMs;
    return;
  }
  if(!txLen_ || hasTx())return;
  if(state_==State::Identify || state_==State::VerifyBaud) {
    if(strncmp(sentence,"PMTK705,",8))return;
    if(strlen(sentence)<14) { fail(Error::Identity);return; }
    const char* end=strchr(sentence+12,',');
    if(strncmp(sentence+8,"AXN_",4) || !end || end==sentence+12 || !end[1] || end[1]==',') {
      fail(Error::Identity);
      return;
    }
    retries_=0;
    if(baudIndex_) {
      state_=State::SwitchBaud;
      request(Command::Baud,now);
    } else {
      state_=State::Set;
      request(Command::SetOutput,now);
    }
  } else if(state_==State::Set) {
    const bool interval=command_==Command::SetInterval;
    const char* ack=interval?"PMTK001,220,":"PMTK001,314,";
    constexpr size_t ackLength=sizeof("PMTK001,220,")-1;
    if(strncmp(sentence,ack,ackLength))return;
    const char* status=sentence+ackLength;
    // Adafruit firmware may echo the applied interval; require 1000 ms
    // when present. PMTK A11 also permits an unadorned success flag.
    if(strcmp(status,"3") && (!interval || strcmp(status,"3,1000"))) {
      fail(Error::Nak);
      return;
    }
    if(interval) {
      rescans_=0;
      error_=Error::None;
      state_=State::Ready;
      deadline_=now+rmcTimeoutMs;
    } else {
      retries_=0;
      state_=State::Readback;
      request(Command::ReadOutput,now);
    }
  } else if(state_==State::Readback && !strncmp(sentence,"PMTK514,",8)) {
    // Verify the selected schedule, including all disabled output rates.
    if(!outputRatesMatch(sentence+8)) { fail(Error::Readback);return; }
    retries_=0;
    state_=State::Set;
    request(Command::SetInterval,now);
  }
}

bool AdafruitGps::qualified(uint32_t now) const {
  return state_==State::Ready && rmc_.qualified(now);
}

uint16_t AdafruitGps::failureMask(uint32_t now) const {
  if(state_!=State::Ready)return ReferenceFailure::ReceiverNotReady;
  return rmc_.navigationFailureMask(now);
}

#endif
