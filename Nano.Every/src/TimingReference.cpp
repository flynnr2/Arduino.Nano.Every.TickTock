#include "TimingReference.h"
#include "SerialParser.h"
#include "PendulumProtocol.h"
#if ENABLE_GNSS_CONTROL
#include "GnssController.h"
#include "AdafruitGps.h"
#include "DiagnosticEventQueue.h"
#include "PendulumCore.h"
#include "PlatformTime.h"
#include "PpsUtcAssociation.h"
#include "PendulumCapture.h"
#define REF_FORMAT(text) text
#define REF_SNPRINTF snprintf

// Reject conflicting historical UART builds instead of silently bridging GNSS
// packets into the recording stream or consuming command bytes as receiver data.
namespace {
bool gnssTxIdle() {
  // The core's software ring can be empty while the last byte is still on
  // the wire. Retune only after the hardware has sent its final stop bit.
  return Serial1.availableForWrite() == SERIAL_TX_BUFFER_SIZE - 1 &&
         (USART1.STATUS & USART_TXCIF_bm);
}

struct Receiver {
  GnssController ublox;
  AdafruitGps adafruit;
  bool pmtk=false;
  void begin(const GnssSettings& s,uint32_t now) { pmtk=s.profile==5;if(pmtk)adafruit.begin(s,now);else ublox.begin(s,now); }
  void service(uint32_t now) { if(pmtk)adafruit.service(now,gnssTxIdle());else ublox.service(now); }
  bool pmtkReady() const { return pmtk && adafruit.state() == AdafruitGps::State::Ready; }
  void ingest(uint8_t b,uint32_t now) { if(pmtk)adafruit.ingest(b,now);else ublox.ingest(b,now); }
  bool takeTxByte(uint8_t& b) { return pmtk?adafruit.takeTxByte(b):ublox.takeTxByte(b); }
  uint16_t failureMask(uint32_t now) const { return pmtk?adafruit.failureMask(now):ublox.failureMask(now); }
  void readObservations(uint32_t now,ReferenceObservations& out) const {
    if(pmtk)adafruit.readObservations(now,out);else ublox.readObservations(now,out);
  }
  uint32_t baud() const { return pmtk?adafruit.baud():ublox.baud(); }
  uint8_t state() const { return pmtk?uint8_t(adafruit.state()):uint8_t(ublox.state()); }
  uint8_t error() const { return pmtk?uint8_t(adafruit.error()):uint8_t(ublox.error()); }
  uint32_t badFrames() const { return pmtk?adafruit.badFrames():ublox.badFrames(); }
  uint32_t invalidRmc() const { return pmtk?adafruit.invalidRmc():0; }
  const char* model() const { return pmtk?adafruit.model():ublox.model(); }
} receiver;
ReferenceSelector selector;
bool resetPending=true, serialConflict=false, rxReady=false;
uint32_t lastGeneration=0,lastBaud=0,lastReport=0;
uint8_t lastState=255,lastError=255;
bool lastExternal=false, eventRetryPending=false;
uint16_t failureMask=ReferenceFailure::SelectorUnstable | ReferenceFailure::UartUnavailable;
uint32_t eventSequence=0,lastEventFailure=0,evaluationMs=0,lastBadFrames=0,lastInvalidRmc=0;
struct ReferenceEvent {
  uint32_t seq,ms,bad;
  uint16_t prev,fail;
  uint8_t src,cfg,err;
  ReferenceObservations observations;
};
DiagnosticEventQueue<ReferenceEvent,3> referenceEvents;
constexpr uint8_t SOURCE_PIN=3;
constexpr FormatBufferOwner FORMAT_OWNER=FormatBufferOwner::PendulumCore;

constexpr uint32_t UART_MAX_BACKLOG_MS = 20U;
constexpr uint32_t RMC_MAX_FRAME_MS = 200U;
constexpr uint32_t TICKS_PER_MS = MAIN_CLOCK_HZ / 1000U;
PpsUtcAssociation ppsUtc;
uint32_t lastUartEmptyMs, frameMs, frameTick, frameSeq, utcSecond, utcTick, utcSeq;
uint32_t publishedSeq, publishedTick, publishedMs;
bool frameTimed, utcPending, ppsPublished;

void resetPpsUtc(uint32_t now) {
  ppsUtc.reset();
  frameTimed = utcPending = ppsPublished = false;
  lastUartEmptyMs = now - UART_MAX_BACKLOG_MS - 1U;
  uint32_t ignored;
  receiver.adafruit.takeUtcEvent(ignored);
}

void observeRmcByte(uint8_t byte, uint32_t now) {
  if (byte == '$') {
    frameTimed = now - lastUartEmptyMs <= UART_MAX_BACKLOG_MS;
    frameMs = now;
    if (frameTimed) {
      frameSeq = capturePpsSeen();
      frameTick = tcb0NowCoherentMainLoop();
      frameTimed = frameSeq == capturePpsSeen();
    }
  }
  receiver.adafruit.ingest(byte, now);
  uint32_t second;
  const auto event = receiver.adafruit.takeUtcEvent(second);
  if (event != AdafruitGps::UtcEvent::None) {
    // Latch the complete observation before another NMEA sentence changes
    // the frame fields. Require completion before the next capture.
    if (event != AdafruitGps::UtcEvent::WholeSecond || !frameTimed ||
        now - frameMs > RMC_MAX_FRAME_MS || frameSeq != capturePpsSeen()) {
      ppsUtc.reset();
      utcPending = false;
    } else {
      utcSecond = second;
      utcTick = frameTick;
      utcSeq = frameSeq;
      utcPending = true;
    }
  }
}

void notePmtkReadyLoss(bool wasReady, uint32_t now) {
  if (!wasReady || receiver.pmtkReady()) return;
  if (!selector.external()) resetPending = true;
  resetPpsUtc(now);
}

void drainRxAt(uint32_t now) {
  const bool wasReady = receiver.pmtkReady();
  uint8_t budget=32;
  while(budget-- && Serial1.available()>0) {
    const uint8_t byte = (uint8_t)Serial1.read();
    if (receiver.pmtk && selector.stable() && !selector.external()) {
      observeRmcByte(byte, now);
      continue;
    }
    receiver.ingest(byte,now);
  }
  if (Serial1.available() == 0) lastUartEmptyMs = now;
  // A same-baud startup notice can arrive in the receive-only USB/EEPROM
  // pump. Invalidate buffered UTC evidence without re-entering the writer.
  notePmtkReadyLoss(wasReady, now);
}

uint16_t evaluateFailureMask(uint32_t now) {
  using namespace ReferenceFailure;
  const uint16_t fail=selector.stable()?0:SelectorUnstable;
  if(serialConflict || !rxReady)return fail | UartUnavailable;
  if(selector.external())return fail | (Tunables::externalPpsQualified?0:ExternalUnqualified);
  return fail | receiver.failureMask(now);
}

void captureReferenceChange(uint32_t now) {
  evaluationMs=now;
  lastBadFrames=receiver.badFrames();
  const uint16_t fail=evaluateFailureMask(now);
  const uint8_t state=receiver.state(), error=serialConflict?255:receiver.error();
  const bool external=selector.external();
  lastInvalidRmc=!external && rxReady?receiver.invalidRmc():0;
  if(fail==failureMask && state==lastState && error==lastError && external==lastExternal)return;
  ++eventSequence;
  if(ReferenceEvent* event=referenceEvents.append()) {
    event->seq=eventSequence;event->ms=now;event->bad=lastBadFrames;
    event->prev=failureMask;event->fail=fail;event->src=external;event->cfg=state;event->err=error;
    event->observations={};
    if(!external && rxReady)receiver.readObservations(now,event->observations);
  }
  failureMask=fail;
  lastState=state;lastError=error;lastExternal=external;
}

bool emitReferenceEvent(const ReferenceEvent& event) {
  char* line=tryAcquireFormatBuffer(FORMAT_OWNER);
  if(!line)return false;
  const ReferenceObservations& data=event.observations;
  const bool navKnown=data.flags & ReferenceObservations::NavKnown;
  const bool stepKnown=data.flags & ReferenceObservations::StepKnown;
  const bool stepNegative=data.flags & ReferenceObservations::StepNegative;
  const int n=REF_SNPRINTF(line,CSV_PAYLOAD_MAX,REF_FORMAT(
      "REF_EVT,v=1,seq=%lu,ms=%lu,prev=%04x,fail=%04x,lost=%lu,src=%u,cfg=%u,err=%u,bad=%lu"
      ",nav_age=%s%lu,step=%s%lu,step_known=%u,rmc=%u,parse=%u,rmc_invalid=%lu"),
      (unsigned long)event.seq,(unsigned long)event.ms,unsigned(event.prev),unsigned(event.fail),
      (unsigned long)referenceEvents.lost(),unsigned(event.src),unsigned(event.cfg),unsigned(event.err),(unsigned long)event.bad,
      navKnown?"":"-",(unsigned long)(navKnown?data.navAge:1),
      stepNegative?"-":"",(unsigned long)data.stepMagnitude,
      unsigned(stepKnown),unsigned(data.rmcStatus),unsigned(data.rmcParse),(unsigned long)data.rmcInvalid);
  const bool sent=n>0 && n<int(CSV_PAYLOAD_MAX) &&
      trySendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line);
  releaseFormatBuffer(FORMAT_OWNER);
  return sent;
}

void emitCurrentReferenceStatus() {
  char* line=tryAcquireFormatBuffer(FORMAT_OWNER);
  if(!line)return;
  const int n=REF_SNPRINTF(line,CSV_PAYLOAD_MAX,REF_FORMAT(
      "ref,src=%s,stable=%u,model=%s,baud=%lu,cfg=%u,err=%u,bad=%lu,eligible=%u,pps=%u,pps_health=%u,blocked=%s,external_ok=%u,v=1,ref_fail=%04x,seq=%lu,lost=%lu,ms=%lu,rmc_invalid=%lu"),
      selector.external()?"external":"gnss",unsigned(selector.stable()),receiver.model(),
      (unsigned long)receiver.baud(),unsigned(lastState),unsigned(lastError),
      (unsigned long)lastBadFrames,unsigned(referencePpsAllowed()),unsigned(ppsReferenceStatus()),unsigned(ppsHealthValid()),
      Tunables::opticalBlockedHigh?"HIGH":"LOW",unsigned(Tunables::externalPpsQualified),unsigned(failureMask),
      (unsigned long)eventSequence,(unsigned long)referenceEvents.lost(),(unsigned long)evaluationMs,(unsigned long)lastInvalidRmc);
  if(n>0 && n<int(CSV_PAYLOAD_MAX))
    sendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line);
  releaseFormatBuffer(FORMAT_OWNER);
}

void reportReferenceAt(uint32_t now) {
  // One best-effort record per pass, with captured transitions ahead of status.
  if(const ReferenceEvent* event=referenceEvents.front()) {
    if(eventRetryPending && uint32_t(now-lastEventFailure)<100)return;
    eventRetryPending=!emitReferenceEvent(*event);
    if(eventRetryPending)lastEventFailure=now;
    else referenceEvents.pop();
  }
  else if(uint32_t(now-lastReport)>=5000) {
    emitCurrentReferenceStatus();
    lastReport=now;
  }
}
}
uint8_t referenceBufferHighWater() { return referenceEvents.highWater(); }
void referenceFrameHighWater(uint16_t& ubxRx,uint8_t& ubxTx,uint8_t& pmtkRx) {
  ubxRx=receiver.ublox.rxHighWater(); ubxTx=receiver.ublox.txHighWater();
  pmtkRx=receiver.adafruit.rxHighWater();
}

void referenceBegin() {
  rxReady=false;
  pinMode(SOURCE_PIN,INPUT); // A.8 external 10k pull-up; independent detection pole.
  const uint32_t now=platformMillis();
  selector.begin(digitalRead(SOURCE_PIN)==LOW,now);
  const GnssSettings cfg={Tunables::receiverProfile,Tunables::receiverTimingMode,
      Tunables::surveyMinSeconds,Tunables::positionAccuracyCm,
      Tunables::fixedXcm,Tunables::fixedYcm,Tunables::fixedZcm};
  receiver.begin(cfg,now);
  resetPpsUtc(now);
  // AVR weak-alias Serial objects cannot be compared in a static_assert.
  serialConflict=(&DATA_SERIAL==&Serial1 || &CMD_SERIAL==&Serial1);
  lastBaud=receiver.baud();
  if(!serialConflict) { Serial1.end();Serial1.begin(lastBaud);rxReady=true; }
  else sendStatus(StatusCode::InternalError,"GNSS requires exclusive Serial1; use USB Serial");
  resetPending=true;lastGeneration=selector.generation();
  captureReferenceChange(now);lastReport=now;
}
bool referencePpsAllowed() { return failureMask==0; }
uint16_t referenceFailureMask() { return failureMask; }
bool referenceConsumeReset() { const bool pending=resetPending;resetPending=false;return pending; }
void referenceSettingsChanged(const TunableConfig& a,const TunableConfig& b) {
  if(a.receiverProfile!=b.receiverProfile || a.receiverTimingMode!=b.receiverTimingMode ||
     a.externalPpsQualified!=b.externalPpsQualified || a.surveyMinSeconds!=b.surveyMinSeconds ||
     a.positionAccuracyCm!=b.positionAccuracyCm || a.fixedXcm!=b.fixedXcm ||
     a.fixedYcm!=b.fixedYcm || a.fixedZcm!=b.fixedZcm) referenceBegin();
}
void emitReferenceStatus() { emitCurrentReferenceStatus(); }
// A long foreground operation may own the shared formatter or be committing
// EEPROM. Drain only receiver bytes here: calling referenceService recursively
// could emit status or admit uncommitted settings while that operation is live.
__attribute__((noinline)) void referenceDrainRx() {
  if(!rxReady || Serial1.available()<=0)return;
  drainRxAt(platformMillis());
}
void referenceService() {
  const uint32_t now=platformMillis();
  selector.observe(digitalRead(SOURCE_PIN)==LOW,now);
  if(selector.generation()!=lastGeneration) {
    lastGeneration=selector.generation();resetPending=true;
    resetPpsUtc(now);
  }
  // Bound foreground UART work. Never wait for bytes or a full transmit buffer.
  if(rxReady) {
    // Keep ingest/freshness on one timestamp: a second millis() sample could
    // otherwise make a newly received epoch appear to be in the future.
    drainRxAt(now);
    const bool wasReady = receiver.pmtkReady();
    receiver.service(now);
    notePmtkReadyLoss(wasReady, now);
    if(lastBaud!=receiver.baud()) {
      lastBaud=receiver.baud();Serial1.end();Serial1.begin(lastBaud);
      if (receiver.pmtk) resetPpsUtc(now);
    }
    uint8_t budget=16;
    while(budget-- && Serial1.availableForWrite()>0) {
      uint8_t byte;if(!receiver.takeTxByte(byte))break;
      Serial1.write(byte);
    }
  }
  captureReferenceChange(now);
  reportReferenceAt(now);
}
void referenceNotePpsCapture(uint32_t seq, uint32_t tick, uint32_t now) {
  publishedSeq = seq;
  publishedTick = tick;
  publishedMs = now;
  ppsPublished = true;
}

void referencePublishPpsUtc() {
  if (!utcPending) return;
  const uint32_t now = platformMillis();
  utcPending = false;
  const uint32_t lag = utcTick - publishedTick;
  if (!selector.stable() || selector.external() || digitalRead(SOURCE_PIN) == LOW ||
      !ppsPublished || publishedSeq != utcSeq || capturePpsSeen() != utcSeq ||
      now - publishedMs > 1200U || lag < PPS_UTC_MIN_MS * TICKS_PER_MS ||
      lag > PPS_UTC_MAX_MS * TICKS_PER_MS) {
    ppsUtc.reset();
    return;
  }
  if (!ppsUtc.observe(utcSeq, publishedTick, utcSecond, now, MAIN_CLOCK_HZ)) return;

  char* line = tryAcquireFormatBuffer(FORMAT_OWNER);
  if (!line) return;
  const int length = snprintf(line, CSV_PAYLOAD_MAX, "PPS_UTC,1,%lu,%lu,%lu",
      (unsigned long)utcSeq, (unsigned long)publishedTick, (unsigned long)utcSecond);
  if (length > 0 && length < int(CSV_PAYLOAD_MAX))
    trySendStatusFromOwnedBuffer(FORMAT_OWNER, StatusCode::ProgressUpdate, line);
  releaseFormatBuffer(FORMAT_OWNER);
}
#else
uint8_t referenceBufferHighWater() { return 0; }
void referenceFrameHighWater(uint16_t& a,uint8_t& b,uint8_t& c) {a=0;b=c=0;}
void referenceBegin() {}
void referenceService() {}
void referenceDrainRx() {}
bool referencePpsAllowed() { return true; }
uint16_t referenceFailureMask() { return 0; }
bool referenceConsumeReset() { return false; }
void referenceSettingsChanged(const TunableConfig&,const TunableConfig&) {}
void emitReferenceStatus() {
  sendStatus(StatusCode::ProgressUpdate,"ref,enabled=0,mode=legacy_pps");
}
#endif
