#include "GnssController.h"
#if GNSS_HAS_UBLOX
#include <string.h>

namespace {
uint32_t u32(const uint8_t* p) { return uint32_t(p[0]) | uint32_t(p[1])<<8 | uint32_t(p[2])<<16 | uint32_t(p[3])<<24; }
void put32(uint8_t* p,uint32_t v) { for(uint8_t i=0;i<4;++i) { p[i]=v; v>>=8; } }
bool contains(const uint8_t* bytes,uint16_t len,const char* word) {
  const size_t n=strlen(word);
  for (uint16_t i=0;i+n<=len;++i) if (!memcmp(bytes+i,word,n)) return true;
  return false;
}
bool due(uint32_t now,uint32_t deadline) { return int32_t(now-deadline)>=0; }
// Reject duplicate and backwards/replayed epochs, including at GPS week rollover.
bool newer(uint32_t next, uint32_t previous) {
  if(next>=604800000UL || previous>=604800000UL) return false;
  const uint32_t d=(next+604800000UL-previous)%604800000UL;
  return d && d<302400000UL;
}
}
const char* GnssController::model() const {
  switch (targetProfile()) {
    case GNSS_TARGET_NEO_M8T: return "NEO-M8T";
    case GNSS_TARGET_NEO_F10T: return "NEO-F10T";
    case GNSS_TARGET_MAX_M10S: return "MAX-M10S";
    case GNSS_TARGET_ZED_F9T: return "ZED-F9T";
    case GNSS_TARGET_MAX_M8Q: return "MAX-M8Q";
    default: return "unconfigured";
  }
}
bool GnssController::identifyM8Q() {
  // UBX-13003221 §2.1: ROM modules can omit MOD from MON-VER. Only
  // accept the documented M8 ROM families when the model is absent.
  if ((rxLen_ - 40) % 30 != 0) return false;
  bool named = false;
  bool protocol18 = false;
  protocol15_ = false;
  for (uint16_t offset = 40; offset < rxLen_; offset += 30) {
    const char* field = reinterpret_cast<const char*>(rx_ + offset);
    if (!memcmp(field, "MOD", 3) && (field[3] == '=' || field[3] == ' ')) {
      if (memcmp(field + 4, "MAX-M8Q", 7) || (field[11] && field[11] != '-')) return false;
      named = true;
    } else if (!memcmp(field, "MAX-M8Q", 8)) {
      named = true;
    } else if (!memcmp(field, "PROTVER 15.00", 14)) {
      protocol15_ = true;
    } else if (!memcmp(field, "PROTVER=18.00", 14)) {
      protocol18 = true;
    }
  }
  if (protocol15_ && protocol18) return false;
  if (named) return true;
  if (memcmp(rx_ + 30, "00080000", 8)) return false;
  return (protocol15_ && !memcmp(rx_, "2.01 (75331)", 12)) ||
         (protocol18 && !memcmp(rx_, "ROM CORE 3.01 (107888)", 22));
}
uint32_t GnssController::baud() const {
  // First try the selected receiver's default; then bounded recovery for a
  // receiver previously configured at another common rate. Never alter its baud.
  switch(baudIndex_) {
    case 0:return targetProfile()==2 || targetProfile()==4 ? 38400UL : 9600UL;
    case 1:return targetProfile()==2 || targetProfile()==4 ? 9600UL : 38400UL;
    case 2:return 115200UL; case 3:return 57600UL; default:return 19200UL;
  }
}
void GnssController::begin(const GnssSettings& settings,uint32_t now) {
  settings_=settings; baudIndex_=step_=retries_=monitor_=rxState_=txLen_=txPos_=0;
  pvtSeen_=tpSeen_=svinSeen_=pvtValid_=tpValid_=svinValid_=false;
  pvtAdvanced_=tpAdvanced_=portPrepared_=false;
  badFrames_=0; error_=Error::None; state_=State::Identify;
  if (!settings.profile) { state_=State::Disabled; error_=Error::NoProfile; return; }
  if (settings.profile > GNSS_TARGET_MAX_M8Q || settings.profile == GNSS_TARGET_ADAFRUIT ||
      settings.profile != targetProfile() || settings.timingMode > 2 ||
      (settings.timingMode && !gnssSupportsSurveyAndFixed(settings.profile)) ||
      !settings.surveySeconds || !settings.accuracyCm || settings.accuracyCm>1000000UL ||
      (settings.timingMode==2 && !settings.xCm && !settings.yCm && !settings.zCm)) {
    state_=State::Failed; error_=Error::InvalidSettings; return;
  }
  request(now);
}
void GnssController::frame(uint8_t cls,uint8_t id,const uint8_t* p,uint8_t len) {
  tx_[0]=0xb5; tx_[1]=0x62; tx_[2]=cls; tx_[3]=id; tx_[4]=len; tx_[5]=0;
  if(len) memcpy(tx_+6,p,len);
  uint8_t a=0,b=0;
  for(uint8_t i=2;i<len+6;++i) { a+=tx_[i]; b+=a; }
  tx_[len+6]=a; tx_[len+7]=b; txLen_=len+8; txPos_=0;
#if ENABLE_BUFFER_DIAGNOSTICS
  if (txLen_ > txPeak_) txPeak_=txLen_;
#endif
}
bool GnssController::takeTxByte(uint8_t& byte) {
  if (!hasTx()) return false; byte=tx_[txPos_++]; return true;
}
// UBX-CFG-VALSET keys: u-blox F10 TIM 3.02 interface description,
// configuration groups TP, TMODE. Values use RAM layer only.
bool GnssController::valset(uint8_t* p,uint8_t& len) const {
  struct KeyValue {
    uint32_t key;
    uint32_t value;
  };
  // UBX configuration values are written to RAM and verified in this order.
  static constexpr KeyValue fields[] = {
    {0x10740001, 1},       // Enable UBX on UART1.
    {0x10740002, 1},       // Enable NMEA on UART1.
    {0x30210001, 1000},    // 1000 ms measurement period.
    {0x30210002, 1},       // One measurement per navigation solution.
    {0x209100ac, 1},       // RMC
    {0x209100bb, 0},       // Disable GGA; RMC provides dated UTC.
    {0x209100c0, ENABLE_GNSS_DIAGNOSTICS},       // GSA
    {0x209100c5, 5 * ENABLE_GNSS_DIAGNOSTICS},       // GSV
    {0x20050023, 0},       // Timepulse period, in place of frequency.
    {0x20050030, 1},       // Pulse length, in place of duty cycle.
    {0x40050002, 1000000}, // Period
    {0x40050003, 1000000}, // Locked period
    {0x40050004, 100000},  // Length
    {0x40050005, 100000},  // Locked length
    {0x10050007, 1},       // Enable timepulse.
    {0x10050008, 1},       // Synchronise to GNSS.
    {0x10050009, 1},       // Use separate locked parameters.
    {0x1005000a, 1},       // Align to top of second.
    {0x1005000b, 1},       // Rising edge.
    {0x2005000c, 0},       // UTC time grid.
    {0x209100ca, 0},       // GLL
    {0x209100b1, 0},       // VTG
    {0x20030001, 0},       // Disable timing mode while position is configured.
    {0x20030002, 0},       // ECEF
    {0x40030003, 0},       // X
    {0x40030004, 0},       // Y
    {0x40030005, 0},       // Z
    {0x20030006, 0},       // X high-precision component
    {0x20030007, 0},       // Y high-precision component
    {0x20030008, 0},       // Z high-precision component
    {0x4003000f, 0},       // Fixed-position accuracy (0.1 mm)
    {0x40030010, 0},       // Survey-in duration (seconds)
    {0x40030011, 0},       // Survey-in accuracy (0.1 mm)
    {0x20030001, 0},       // Enable selected timing mode after readback.
  };
  constexpr uint8_t firstTimingModeField = 22;
  const uint8_t i = step_;
  if (i >= sizeof(fields) / sizeof(fields[0]) ||
      (i >= firstTimingModeField && targetProfile() == 3)) return false;

  const uint32_t k = fields[i].key;
  uint32_t v = fields[i].value;
  // Key bits 30:28 encode the storage width. Codes 1 (logical) and 2
  // both use one byte. Codes 3 and 4 use two and four bytes respectively.
  const uint8_t sizeCode = k >> 28;
  const uint8_t size = sizeCode <= 2 ? 1 : (sizeCode == 3 ? 2 : 4);
  switch (i - firstTimingModeField) {
    case 2: v = uint32_t(settings_.xCm); break;
    case 3: v = uint32_t(settings_.yCm); break;
    case 4: v = uint32_t(settings_.zCm); break;
    case 8:
    case 10: v = settings_.accuracyCm * 100UL; break;
    case 9: v = settings_.surveySeconds; break;
    case 11: v = settings_.timingMode; break;
  }
  len=8+size;
  p[1]=1; // version 0, RAM layer, no transaction
  put32(p+4,k);put32(p+8,v);
  return true;
}
bool GnssController::config(uint8_t& id,uint8_t* p,uint8_t& len) const {
  memset(p,0,40);
  if(usesM8Config()) {
    if(step_==0) {
      id=0x31;
      len=32;
      p[1] = targetProfile() == GNSS_TARGET_MAX_M8Q && protocol15_ ? 0 : 1;
      put32(p+8,1000000);put32(p+12,1000000);put32(p+16,100000);put32(p+20,100000);
      put32(p+28,0x77); // active, GPS lock, locked-other, length, align, positive, UTC
    } else if(step_==1 && targetProfile()==GNSS_TARGET_NEO_M8T) { id=0x3d;len=28;p[0]=settings_.timingMode;
      put32(p+4,uint32_t(settings_.xCm));put32(p+8,uint32_t(settings_.yCm));put32(p+12,uint32_t(settings_.zCm));
      put32(p+16,settings_.accuracyCm*10);put32(p+20,settings_.surveySeconds);put32(p+24,settings_.accuracyCm*10);
    } else if(step_==2) { id=0;len=20;memcpy(p,port_,20); }
    else if(step_==3) { id=8;len=6;p[0]=0xe8;p[1]=3;p[2]=1; } // 1000 ms, one measurement per solution, UTC
    else if(step_>=4 && step_<=9) { id=1;len=3;p[0]=0xf0;
      const uint8_t ids[]={4,0,2,3,1,5}; // RMC, GGA, GSA, GSV, GLL, VTG
      const uint8_t rates[]={1,0,ENABLE_GNSS_DIAGNOSTICS,5 * ENABLE_GNSS_DIAGNOSTICS,0,0};
      p[1]=ids[step_-4];p[2]=rates[step_-4];
    } else return false;
  } else {
    id=0x8a;
    return valset(p,len);
  }
  return true;
}
void GnssController::request(uint32_t now) {
  uint8_t p[40],id,len;
  if(state_==State::Identify) frame(0x0a,0x04,nullptr,0);
  else if(state_==State::Set) {
    if(!config(id,p,len)) { state_=State::Ready;nextMonitor_=now;return; }
    frame(6,id,p,len);
  } else if(state_==State::Readback) {
    if(usesM8Config()) {
      if(step_==2) { p[0]=1;frame(6,0,p,1); }
      else if(step_>=4) { config(id,p,len);frame(6,1,p,2); }
      else frame(6,step_==0?0x31:step_==1?0x3d:8,nullptr,0);
    } else {
      config(id,p,len);
      p[1]=0; // VALGET uses RAM layer 0 and stops after the key.
      frame(6,0x8b,p,8);
    }
  }
  deadline_=now+1200;
}
void GnssController::advance(uint32_t now) {
  ++step_;
  // The MAX-M8Q has no CFG-TMODE2. Both M8 profiles poll UART1 before writing it.
  if (targetProfile() == GNSS_TARGET_MAX_M8Q && step_ == 1) ++step_;
  retries_=0;
  state_=(usesM8Config() && step_==2)?State::Readback:State::Set;
  request(now);
}
void GnssController::service(uint32_t now) {
  if(rxState_ && uint32_t(now-lastByte_)>250) { rxState_=0; ++badFrames_; }
  if(state_==State::Ready) {
    if(!hasTx() && due(now,nextMonitor_)) {
      if(monitor_==0)frame(1,7,nullptr,0); // poll NAV-PVT
      else if(monitor_==1)frame(0x0d,1,nullptr,0); // poll TIM-TP
      else frame(targetProfile()==1 || targetProfile()==2?0x0d:1,targetProfile()==1 || targetProfile()==2?4:0x3b,nullptr,0);
      const uint8_t pollCount = surveyActive() ? 3 : 2;
      if (++monitor_ == pollCount) monitor_ = 0;
      nextMonitor_=now+300;
    }
    return;
  }
  if(state_==State::Disabled || state_==State::Failed || !due(now,deadline_))return;
  if(++retries_<3) { request(now);return; }
  if(state_==State::Identify && ++baudIndex_<5) { retries_=0;rxState_=0;request(now);return; }
  state_=State::Failed;error_=Error::Timeout;
}
void GnssController::ingest(uint8_t byte,uint32_t now) {
  lastByte_=now;
  if(rxState_==0) { if(byte==0xb5)rxState_=1;return; }
  if(rxState_==1) { rxState_=byte==0x62?2:(byte==0xb5?1:0);ckA_=ckB_=0;return; }
  if(rxState_>=2 && rxState_<=6) { ckA_+=byte;ckB_+=ckA_; }
  switch(rxState_) {
    case 2:cls_=byte;rxState_=3;break;
    case 3:id_=byte;rxState_=4;break;
    case 4:rxLen_=byte;rxState_=5;break;
    case 5:rxLen_|=uint16_t(byte)<<8;rxPos_=0;
      if(rxLen_>sizeof rx_) { ++badFrames_;rxState_=0; }
      else rxState_=rxLen_?6:7;break;
    case 6:rx_[rxPos_++]=byte;
#if ENABLE_BUFFER_DIAGNOSTICS
      if (rxPos_ > rxPeak_) rxPeak_=rxPos_;
#endif
      if(rxPos_==rxLen_)rxState_=7;break;
    case 7:if(byte==ckA_)rxState_=8;else { ++badFrames_;rxState_=0; }break;
    case 8:rxState_=0;if(byte==ckB_)received(now);else ++badFrames_;break;
    default:rxState_=0;
  }
}
void GnssController::received(uint32_t now) {
  if(state_==State::Identify && cls_==0x0a && id_==4 && rxLen_>=40) {
    const bool identified = targetProfile() == GNSS_TARGET_MAX_M8Q
        ? identifyM8Q() : contains(rx_,rxLen_,model());
    if(!identified) { state_=State::Failed;error_=Error::Identity;return; }
    state_=State::Set;retries_=0;request(now);return;
  }
  if((state_==State::Set || state_==State::Readback) && cls_==5 && rxLen_==2 && rx_[0]==6) {
    uint8_t id,p[40],len;config(id,p,len);
    if(rx_[1]!=(state_==State::Readback && !usesM8Config()?0x8b:id))return;
    if(id_==0) { state_=State::Failed;error_=Error::Nak;return; }
    if(state_==State::Set && id_==1) { state_=State::Readback;retries_=0;request(now); }
    return;
  }
  if(state_==State::Readback && cls_==6) {
    uint8_t id,p[40],len;config(id,p,len);bool matches=false;
    if(usesM8Config() && step_==2 && id_==0 && !portPrepared_) {
      if(rxLen_!=20 || rx_[0]!=1 || u32(rx_+8)!=baud()) {state_=State::Failed;error_=Error::Readback;return;}
      memcpy(port_,rx_,20);port_[14]|=3;portPrepared_=true;
      state_=State::Set;retries_=0;request(now);return;
    }
    if(usesM8Config() && id_==id) {
      // CFG-TP5 rfGroupDelay is read-only and can vary with the module.
      if (targetProfile() == GNSS_TARGET_MAX_M8Q && step_ == 0 && rxLen_ == len)
        memcpy(p + 6, rx_ + 6, 2);
      if(step_>=4)matches=rxLen_==8 && rx_[0]==p[0] && rx_[1]==p[1] && rx_[3]==p[2];
      else matches=rxLen_==len && !memcmp(rx_,p,len);
    } else if(!usesM8Config() && id_==0x8b) {
      // VALGET returns the same key and value as VALSET, with a version 1
      // header, RAM layer 0 and position 0. Check the entire expected reply.
      p[0]=1; p[1]=0;
      matches=rxLen_==len && !memcmp(rx_,p,len);
    } else return;
    if(!matches) { state_=State::Failed;error_=Error::Readback;return; }
    advance(now);return;
  }
  if(state_!=State::Ready)return;
  if(cls_==1 && id_==7 && rxLen_==92) {
    const uint32_t tow=u32(rx_);
    const bool valid=(rx_[11]&7)==7 && (rx_[21]&1) && (rx_[20]==3 || rx_[20]==5) && u32(rx_+12)<=1000;
    if(!valid) pvtValid_=false;
    if(tow<604800000UL && (!pvtSeen_ || newer(tow,pvtTow_))) {
      if(pvtSeen_)pvtAdvanced_=true;
      pvtMs_=now;pvtTow_=tow;pvtSeen_=true;pvtValid_=valid;
    }
  } else if(cls_==0x0d && id_==1 && rxLen_==16) {
    const uint32_t tow=u32(rx_);
    const bool valid=(rx_[14]&0x33)==3 && u32(rx_+4)==0;
    if(!valid) tpValid_=false;
    if(tow<604800000UL && (!tpSeen_ || newer(tow,tpTow_))) {
      if(tpSeen_)tpAdvanced_=true;
      tpMs_=now;tpTow_=tow;tpSeen_=true;tpValid_=valid;
    }
  } else if(surveyActive()) {
    if((targetProfile()==1 || targetProfile()==2) && cls_==0x0d && id_==4 && rxLen_==28) {
      // TIM-SVIN meanV is variance in mm², whereas the setting is cm.
      // Saturate the squared bound to avoid overflow on small MCUs.
      const uint32_t mm=settings_.accuracyCm*10;
      const uint32_t limit=mm>65535UL ? 0xffffffffUL : mm*mm;
      svinSeen_=true;svinMs_=now;
      svinValid_=rx_[24]==1 && rx_[25]==0 && u32(rx_)>=settings_.surveySeconds && u32(rx_+16)<=limit;
    } else if(targetProfile()==4 && cls_==1 && id_==0x3b && rxLen_==40) {
      const uint32_t tow=u32(rx_+4);
      const bool valid=rx_[36]==1 && rx_[37]==0 && u32(rx_+8)>=settings_.surveySeconds && u32(rx_+28)<=settings_.accuracyCm*100;
      if(!valid) svinValid_=false;
      if(tow<604800000UL && (!svinSeen_ || newer(tow,svinTow_))) {
        svinSeen_=true;svinMs_=now;svinTow_=tow;svinValid_=valid;
      }
    }
  }
}
bool GnssController::qualified(uint32_t now) const {
  if(state_!=State::Ready || !pvtAdvanced_ || !tpAdvanced_ || !pvtValid_ || !tpValid_ ||
     uint32_t(now-pvtMs_)>2500 || uint32_t(now-tpMs_)>2500)return false;
  // NAV-PVT uses GPS time of week; UTC-grid TIM-TP uses UTC time of
  // week. Their absolute values differ by the current leap-second offset.
  // Require each independently to advance and remain fresh instead.
  return !surveyActive() || (svinSeen_ && svinValid_ && uint32_t(now-svinMs_)<=2500);
}

uint16_t GnssController::failureMask(uint32_t now) const {
  using namespace ReferenceFailure;
  if(state_!=State::Ready)return ReceiverNotReady;
  const uint8_t pulse=navigation(tpSeen_,tpValid_,tpAdvanced_,uint32_t(now-tpMs_));
  // Version 1 allocates the same four checks to TIM-TP, five bits higher.
  uint16_t fail=navigation(pvtSeen_,pvtValid_,pvtAdvanced_,uint32_t(now-pvtMs_)) | (uint16_t(pulse)<<5);
  if(surveyActive()) {
    if(!svinSeen_)fail|=SurveyUnseen;
    else {
      if(!svinValid_)fail|=SurveyInvalid;
      if(uint32_t(now-svinMs_)>2500)fail|=SurveyStale;
    }
  }
  return fail;
}

void GnssController::readObservations(uint32_t now,ReferenceObservations& out) const {
  if(pvtSeen_) {out.flags|=ReferenceObservations::NavKnown;out.navAge=now-pvtMs_;}
}

#endif
