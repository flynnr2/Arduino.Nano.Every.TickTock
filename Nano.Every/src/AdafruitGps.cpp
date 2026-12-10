#include "AdafruitGps.h"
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

int hex(char c) { if(c>='0'&&c<='9')return c-'0';if(c>='A'&&c<='F')return c-'A'+10;if(c>='a'&&c<='f')return c-'a'+10;return -1; }
bool digits(const char* p,uint8_t n) { for(uint8_t i=0;i<n;++i)if(p[i]<'0'||p[i]>'9')return false;return true; }
uint8_t pair(const char* p) { return uint8_t((p[0]-'0')*10+p[1]-'0'); }
// MT3339 PMTK A11 documents 19 output-rate fields, but the bench-tested
// Adafruit receiver returns 22: the same 19 rates plus three zero fields.
// Do not assume the older document describes every receiver firmware layout.
// Accept only these two bounded layouts, validating all rates and requiring
// the extension to remain disabled; extra fields are not blindly ignored.
bool outputRatesMatch(const char* p) {
  for(uint8_t i=0;i<22;++i) {
    const char expected=(i==1||i==3||i==4)?'1':i==5?'5':'0';
    if(*p++!=expected)return false;
    if(!*p)return i==18 || i==21;
    if(*p++!=',')return false;
  }
  return false;
}
// RMC time and date are UTC. Represent the entire 2000..2099 interval
// in seconds, avoiding a 24-hour rollover or stale date accepting a replay.
bool epoch(const char* time,const char* date,uint32_t& result) {
  if (!digits(time, 6) || !digits(date, 6) || date[6]) return false;
  if(time[6] && time[6]!='.')return false;
  if(time[6]=='.') { if(!time[7])return false;for(const char* p=time+7;*p;++p)if(*p<'0'||*p>'9')return false; }
  const uint8_t h=pair(time),m=pair(time+2),s=pair(time+4),d=pair(date),month=pair(date+2),year=pair(date+4);
  if(h>23||m>59||s>59||month<1||month>12||d<1)return false;
  constexpr uint16_t monthStart[] = {0,31,59,90,120,151,181,212,243,273,304,334,365};
  const bool leap = year % 4 == 0; // 2000 through 2099.
  const uint16_t day = monthStart[month - 1] + d;
  if (day > monthStart[month] + (month == 2 && leap)) return false;
  const uint32_t totalDays = 365UL * year + (year + 3) / 4 + day - 1 + (month > 2 && leap);
  const uint16_t minutes = uint16_t(h) * 60U + m;
  result = totalDays * 86400UL + uint32_t(minutes) * 60U + s;
  return true;
}
}
uint32_t AdafruitGps::baud() const { return baudRates[baudIndex_]; }

void AdafruitGps::begin(const GnssSettings& settings,uint32_t now) {
  baudIndex_=retries_=rescans_=rxLen_=txLen_=txPos_=0;badFrames_=0;
  rmcInvalid_=0;rmcStatus_=0;rmcParse_=RmcParseOutcome::None;stepFlags_=0;
  collecting_=seen_=advanced_=valid_=false;error_=Error::None;state_=State::Identify;
  utcEvent_ = UtcEvent::None;
  if(settings.profile!=5 || settings.timingMode!=0) { fail(Error::InvalidSettings);return; }
  request(Command::Release,now);
}
void AdafruitGps::request(Command cmd,uint32_t now) {
  // Store the exact wire frames in Command order. The receiver tests derive
  // checksums independently and verify each command's bytes and baud.
  static constexpr PmtkFrame frames[] = {
    pmtkFrame("$PMTK605*31\r\n"),
    pmtkFrame("$PMTK251,38400*27\r\n"),
    pmtkFrame("$PMTK314,0,1,0,1,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0*2C\r\n"),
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
  collecting_=seen_=advanced_=valid_=false;
  rmcStatus_=stepFlags_=0;
  rmcParse_=RmcParseOutcome::None;
  utcEvent_=UtcEvent::None;
  deadline_=now+commandTimeoutMs;
}
void AdafruitGps::rescan(Error error,uint32_t now) {
  if(rescans_==maxRescans) { fail(error);return; }
  ++rescans_;
  error_=error;
  baudIndex_=retries_=rxLen_=0;
  collecting_=false;
  state_=State::Identify;
  request(Command::Release,now);
}
void AdafruitGps::service(uint32_t now,bool txIdle) {
  if(collecting_ && uint32_t(now-lastByte_)>250) { collecting_=false;rxLen_=0; }
  if(state_==State::Failed || state_==State::Disabled)return;
  if(state_==State::SwitchBaud && !hasTx() && txIdle) {
    // PMTK251 can take effect before its ACK arrives. Require a new release
    // reply at the target rate after the last stop bit has left the host.
    baudIndex_=retries_=rxLen_=txPos_=txLen_=0;
    collecting_=false;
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
    retries_=rxLen_=0;
    collecting_=false;
    request(Command::Release,now);
  } else {
    rescan(state_==State::VerifyBaud ? Error::BaudVerification : Error::Timeout,now);
  }
}
bool AdafruitGps::hasRmcHeader() const {
  return rxLen_>=6 && rx_[0]=='G' && rx_[2]=='R' && rx_[3]=='M' && rx_[4]=='C' && rx_[5]==',';
}
void AdafruitGps::rejectFrame() {
  ++badFrames_;
  if(state_!=State::Ready || !hasRmcHeader())return;
  rmcStatus_=0;rmcParse_=RmcParseOutcome::MalformedFrame;stepFlags_=0;
  utcEvent_ = UtcEvent::Invalid;
}
void AdafruitGps::ingest(uint8_t byte,uint32_t now) {
  lastByte_=now;
  if(byte=='$') {collecting_=true;rxLen_=0;return;}
  if(!collecting_)return;
  if(byte=='\r')return;
  if(byte=='\n') {
    collecting_=false;
    if(rxLen_<4 || rx_[rxLen_-3]!='*') {rejectFrame();return;}
    int a=hex(rx_[rxLen_-2]),b=hex(rx_[rxLen_-1]);uint8_t sum=0;
    if(a<0||b<0) {rejectFrame();return;}
    for(uint8_t i=0;i<rxLen_-3;++i)sum^=uint8_t(rx_[i]);
    if(sum!=uint8_t(a*16+b)) {rejectFrame();return;}
    rx_[rxLen_-3]=0;received(now);return;
  }
  if(byte<32 || byte>126 || rxLen_>=sizeof(rx_)-1) {collecting_=false;rejectFrame();return;}
  rx_[rxLen_++]=char(byte);
#if ENABLE_BUFFER_DIAGNOSTICS
  if (rxLen_ > rxPeak_) rxPeak_=rxLen_;
#endif
}
void AdafruitGps::received(uint32_t now) {
  if(state_==State::Ready || state_==State::Set || state_==State::Readback) {
    if(!strcmp(rx_,"PMTK010,001")) { recover(Error::ReceiverRestart,now);return; }
  }
  if(state_==State::Ready) {
    if(hasRmcHeader()) {
      deadline_=now+rmcTimeoutMs;
      receiveRmc(now);
    }
    return;
  }
  if(!txLen_ || hasTx())return;
  if(state_==State::Identify || state_==State::VerifyBaud) {
    if(strncmp(rx_,"PMTK705,",8))return;
    if(strlen(rx_)<14) { fail(Error::Identity);return; }
    const char* end=strchr(rx_+12,',');
    if(strncmp(rx_+8,"AXN_",4) || !end || end==rx_+12 || !end[1] || end[1]==',') {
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
    if(strncmp(rx_,ack,ackLength))return;
    const char* status=rx_+ackLength;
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
  } else if(state_==State::Readback && !strncmp(rx_,"PMTK514,",8)) {
    // RMC/GGA/GSA every fix and GSV every fifth fix feed the passive Pi
    // gpsd monitor. The remaining documented sentence rates stay disabled.
    if(!outputRatesMatch(rx_+8)) { fail(Error::Readback);return; }
    retries_=0;
    state_=State::Set;
    request(Command::SetInterval,now);
  }
}

void AdafruitGps::receiveRmc(uint32_t now) {
  utcEvent_ = UtcEvent::Invalid;
  if(!rx_[6]) {
    rmcStatus_=0;rmcParse_=RmcParseOutcome::MalformedFields;stepFlags_=0;
    return;
  }
  char* fields[10];uint8_t count=0;char* p=rx_+6;fields[count++]=p;
  for(;*p && count<10;++p)if(*p==',') {*p=0;fields[count++]=p+1;}
  uint32_t t=0;
  const bool complete=count==10;
  rmcStatus_=count>=2 && fields[1][0] && !fields[1][1] ? uint8_t(fields[1][0]) : 0;
  const bool timestamp=complete && epoch(fields[0],fields[8],t);
  stepFlags_=0;
  if(seen_ && timestamp) {
    stepFlags_=ReferenceObservations::StepKnown;
    if(t<lastEpoch_) {
      stepFlags_|=ReferenceObservations::StepNegative;
      stepMagnitude_=lastEpoch_-t;
    } else stepMagnitude_=t-lastEpoch_;
  }
  if(rmcStatus_!='A' || !timestamp) {
    rmcParse_=!complete?RmcParseOutcome::MalformedFields:
        rmcStatus_!='A'?RmcParseOutcome::InactiveStatus:RmcParseOutcome::InvalidEpoch;
    ++rmcInvalid_;valid_=false;return;
  }
  if(!seen_ || t>lastEpoch_) {
    advanced_=seen_ && t-lastEpoch_==1;
    rmcParse_=!seen_?RmcParseOutcome::FirstAccepted:
        advanced_?RmcParseOutcome::Consecutive:RmcParseOutcome::ForwardGap;
    seen_=true;valid_=true;lastEpoch_=t;lastValid_=now;
    // The UTC label must describe a whole-second solution, without rounding.
    const char* fraction = fields[0] + 6;
    if (*fraction == '.') {
      ++fraction;
      while (*fraction == '0') ++fraction;
    }
    if (!*fraction) utcEvent_ = UtcEvent::WholeSecond;
  } else rmcParse_=t==lastEpoch_?RmcParseOutcome::Duplicate:RmcParseOutcome::Backward;
}
bool AdafruitGps::qualified(uint32_t now) const {
  return state_==State::Ready && advanced_ && valid_ && uint32_t(now-lastValid_)<=2500;
}

uint16_t AdafruitGps::failureMask(uint32_t now) const {
  if(state_!=State::Ready)return ReferenceFailure::ReceiverNotReady;
  return ReferenceFailure::navigation(seen_,valid_,advanced_,uint32_t(now-lastValid_));
}

void AdafruitGps::readObservations(uint32_t now,ReferenceObservations& out) const {
  if(seen_) {out.flags|=ReferenceObservations::NavKnown;out.navAge=now-lastValid_;}
  out.flags|=stepFlags_;
  if(stepFlags_)out.stepMagnitude=stepMagnitude_;
  out.rmcStatus=rmcStatus_;
  out.rmcParse=rmcParse_;
  out.rmcInvalid=rmcInvalid_;
}
