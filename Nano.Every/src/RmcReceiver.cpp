#include "RmcReceiver.h"

namespace {
int hex(char c) { if(c>='0'&&c<='9')return c-'0';if(c>='A'&&c<='F')return c-'A'+10;if(c>='a'&&c<='f')return c-'a'+10;return -1; }
bool digits(const char* p,uint8_t n) { for(uint8_t i=0;i<n;++i)if(p[i]<'0'||p[i]>'9')return false;return true; }
uint8_t pair(const char* p) { return uint8_t((p[0]-'0')*10+p[1]-'0'); }
// RMC time and date are UTC. Represent the entire 2000..2099 interval
// in seconds, avoiding a 24-hour rollover or stale date accepting a replay.
bool epoch(const char* time,const char* date,uint32_t& result,uint32_t& fraction) {
  if (!digits(time, 6) || !digits(date, 6) || date[6]) return false;
  const char* decimal = time + 6;
  if (*decimal && (*decimal++ != '.' || !*decimal)) return false;
  // Normalize to millionths. Extra trailing zeros are exact, so accept
  // those spellings, but reject any nonzero digit beyond six places.
  fraction = 0;
  for (uint8_t i=0; i<6; ++i) {
    fraction *= 10;
    if (*decimal) {
      const uint8_t digit = *decimal++ - '0';
      if (digit > 9) return false;
      fraction += digit;
    }
  }
  while (*decimal) if (*decimal++ != '0') return false;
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

void RmcReceiver::reset() {
  badFrames_=rmcInvalid_=0;
  clearRxEvidence();
  resetContext();
}

void RmcReceiver::resetContext() {
  clearFrame();
  resetRmc();
  rmcStatus_=stepFlags_=0;
  rmcParse_=RmcParseOutcome::None;
  observed_=frameReady_=streamFault_=timestampValid_=false;
}

void RmcReceiver::interruptFrame(bool monitorRmc) {
  if (collecting_) {
    rxEvidence_|=RmcRxEvidence::IncompleteFrame;
    streamFault_=true;
    flagMalformedRmc(monitorRmc);
  }
  clearFrame();
}

void RmcReceiver::service(uint32_t now,bool monitorRmc) {
  if (collecting_ && uint32_t(now-lastByte_)>250) interruptFrame(monitorRmc);
}

bool RmcReceiver::hasRmcHeader() const {
  return rxLen_>=6 && rx_[0]=='G' && rx_[2]=='R' && rx_[3]=='M' && rx_[4]=='C' && rx_[5]==',';
}
void RmcReceiver::rejectFrame(bool monitorRmc) {
  rxEvidence_|=RmcRxEvidence::RejectedFrame;
  ++badFrames_;
  streamFault_=true;
  flagMalformedRmc(monitorRmc);
}
void RmcReceiver::flagMalformedRmc(bool monitorRmc) {
  if(!monitorRmc || !hasRmcHeader())return;
  rmcStatus_=0;rmcParse_=RmcParseOutcome::MalformedFrame;stepFlags_=0;
  frameReady_=true;
  timestampValid_=false;
}
bool RmcReceiver::ingest(uint8_t byte,uint32_t now,bool monitorRmc) {
  lastByte_=now;
  if(byte=='$') {
    interruptFrame(monitorRmc);
    collecting_=true;
    return false;
  }
  if(!collecting_) {
    if(byte!='\r' && byte!='\n') {rxEvidence_|=RmcRxEvidence::UnframedBytes;streamFault_=true;}
    return false;
  }
  if(byte=='\r')return false;
  if(byte=='\n') {
    collecting_=false;
    if(rxLen_<4 || rx_[rxLen_-3]!='*') {rejectFrame(monitorRmc);return false;}
    int a=hex(rx_[rxLen_-2]),b=hex(rx_[rxLen_-1]);uint8_t sum=0;
    if(a<0||b<0) {rejectFrame(monitorRmc);return false;}
    for(uint8_t i=0;i<rxLen_-3;++i)sum^=uint8_t(rx_[i]);
    if(sum!=uint8_t(a*16+b)) {rejectFrame(monitorRmc);return false;}
    rx_[rxLen_-3]=0;
    if (monitorRmc && hasRmcHeader()) receiveRmc();
    return true;
  }
  if(byte<32 || byte>126 || rxLen_>=sizeof(rx_)-1) {collecting_=false;rejectFrame(monitorRmc);return false;}
  rx_[rxLen_++]=char(byte);
#if ENABLE_BUFFER_DIAGNOSTICS
  if (rxLen_ > rxPeak_) rxPeak_=rxLen_;
#endif
  return false;
}

void RmcReceiver::receiveRmc() {
  frameReady_=true;
  char* fields[10];
  uint8_t count=1;
  fields[0]=rx_+6;
  for(char* p=fields[0];*p && count<10;++p) {
    if(*p==',') {*p=0;fields[count++]=p+1;}
  }
  uint32_t second=0, fraction=0;
  const bool complete=count==10;
  rmcStatus_=count>=2 && fields[1][0] && !fields[1][1] ? uint8_t(fields[1][0]) : 0;
  const bool timestamp=complete && epoch(fields[0],fields[8],second,fraction);
  timestampValid_=timestamp;
#if ENABLE_RMC_STATS
  // Count before status, duplicate, PPS association and grace checks.
  if (timestamp) {
    ++rmcSeen;
    if (fraction) {
      ++fracSeen;
      if (auto* event=fractions.append()) {
        event->fractionUs=fraction;
        event->utc=second;
        event->ordinal=rmcSeen;
        event->status=rmcStatus_;
      }
    }
  }
#endif
  stepFlags_=0;
  if(seen_ && timestamp) {
    stepFlags_=ReferenceObservations::StepKnown;
    if(second<lastEpoch_) {
      stepFlags_|=ReferenceObservations::StepNegative;
      stepMagnitude_=lastEpoch_-second;
    } else stepMagnitude_=second-lastEpoch_;
  }
  if(rmcStatus_!='A' || !timestamp) {
    rxEvidence_|=RmcRxEvidence::RejectedRmc;
    rmcParse_=!complete?RmcParseOutcome::MalformedFields:
        rmcStatus_!='A'?RmcParseOutcome::InactiveStatus:RmcParseOutcome::InvalidEpoch;
    ++rmcInvalid_;
    valid_=false;
    if (timestamp) {
      observed_=true;
      observedSecond_=second;
      observedFraction_=fraction;
    }
    return;
  }
  if(observed_ && second==observedSecond_) {
    rxEvidence_|=RmcRxEvidence::Duplicate;
    rmcParse_=fraction==observedFraction_ ? RmcParseOutcome::Duplicate :
        RmcParseOutcome::SameSecondDifferentFraction;
  } else if(fraction) {
    rmcParse_=RmcParseOutcome::FractionalTimestamp;
  } else if(!seen_) {
    rmcParse_=RmcParseOutcome::FirstAccepted;
  } else if(second<lastEpoch_) {
    rmcParse_=RmcParseOutcome::Backward;
    rxEvidence_|=RmcRxEvidence::Backward;
  } else if(second-lastEpoch_<=1U) {
    rmcParse_=RmcParseOutcome::Consecutive;
  } else {
    rmcParse_=RmcParseOutcome::ForwardGap;
    rxEvidence_|=RmcRxEvidence::AcceptedTimeGap;
  }
  observed_=true;
  observedSecond_=second;
  observedFraction_=fraction;
}

bool RmcReceiver::takeRmcFrame(RmcFrame& frame) {
  if (!frameReady_) return false;
  frameReady_=false;
  frame={timestampValid_?observedSecond_:0,timestampValid_?observedFraction_:0,
         rmcStatus_,rmcParse_,timestampValid_};
  return true;
}

bool RmcReceiver::takeStreamFault() {
  const bool fault=streamFault_;
  streamFault_=false;
  return fault;
}

void RmcReceiver::acceptRmc(uint32_t second,uint32_t now,bool advancing) {
  seen_=valid_=true;
  advanced_=advancing;
  lastEpoch_=second;
  lastValid_=now;
}
bool RmcReceiver::qualified(uint32_t now) const {
  return advanced_ && valid_ && uint32_t(now-lastValid_)<=2500;
}

uint16_t RmcReceiver::navigationFailureMask(uint32_t now) const {
  return ReferenceFailure::navigation(seen_,valid_,advanced_,uint32_t(now-lastValid_));
}

void RmcReceiver::readObservations(uint32_t now,ReferenceObservations& out) const {
  if(seen_) {out.flags|=ReferenceObservations::NavKnown;out.navAge=now-lastValid_;}
  out.flags|=stepFlags_;
  if(stepFlags_)out.stepMagnitude=stepMagnitude_;
  out.rmcStatus=rmcStatus_;
  out.rmcParse=rmcParse_;
  out.rmcInvalid=rmcInvalid_;
}
