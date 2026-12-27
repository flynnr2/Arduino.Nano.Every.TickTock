#include "TimingReference.h"
#include "SerialParser.h"
#include "PendulumProtocol.h"
#if GNSS_HAS_RECEIVER
#include "GnssController.h"
#include "DiagnosticEventQueue.h"
#include "PendulumCore.h"
#include "PlatformTime.h"
#include "PpsUtcAssociation.h"
#include "PendulumCapture.h"
#include "RmcReceiver.h"
#include "UartDiagnostics.h"
#if GNSS_HAS_PMTK
#include "AdafruitGps.h"
#endif
#define REF_FORMAT(text) text
#define REF_SNPRINTF snprintf

// Reject conflicting historical UART builds instead of silently bridging GNSS
// packets into the recording stream or consuming command bytes as receiver data.
namespace {
#if GNSS_HAS_PMTK
bool gnssTxIdle() {
  // The core's software ring can be empty while the last byte is still on
  // the wire. Retune only after the hardware has sent its final stop bit.
  return Serial1.availableForWrite() == SERIAL_TX_BUFFER_SIZE - 1 &&
         (USART1.STATUS & USART_TXCIF_bm);
}
#endif

struct Receiver {
#if GNSS_HAS_UBLOX
  GnssController ublox;
#endif
#if GNSS_HAS_PMTK
  AdafruitGps adafruit;
#else
  RmcReceiver nmea;
#endif
#if GNSS_TARGET == GNSS_TARGET_ALL
  bool pmtk=false;
  bool usesPmtk() const { return pmtk; }
#else
  static constexpr bool usesPmtk() { return GNSS_HAS_PMTK; }
#endif

  RmcReceiver& rmc() {
#if GNSS_HAS_PMTK
    return adafruit.rmc();
#else
    return nmea;
#endif
  }
  void begin(const GnssSettings& settings,uint32_t now) {
#if GNSS_TARGET == GNSS_TARGET_ALL
    pmtk=settings.profile==GNSS_TARGET_ADAFRUIT;
#endif
#if GNSS_HAS_PMTK
    if (usesPmtk()) {
      adafruit.begin(settings,now);
      return;
    }
#endif
#if GNSS_HAS_UBLOX
    rmc().reset();
    ublox.begin(settings,now);
#endif
  }
  bool ready() const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return adafruit.state()==AdafruitGps::State::Ready;
#endif
#if GNSS_HAS_UBLOX
    return ublox.state()==GnssController::State::Ready;
#else
    return false;
#endif
  }
  uint16_t nativeFailureMask(uint32_t now __attribute__((unused))) const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return ready()?0:ReferenceFailure::ReceiverNotReady;
#endif
#if GNSS_HAS_UBLOX
    return ublox.failureMask(now);
#else
    return ReferenceFailure::ReceiverNotReady;
#endif
  }
  void service(uint32_t now) {
#if GNSS_HAS_PMTK
    if (usesPmtk()) {
      adafruit.service(now,gnssTxIdle());
      return;
    }
#endif
#if GNSS_HAS_UBLOX
    ublox.service(now);
    rmc().service(now,ready());
#endif
  }
  bool isUbxByte(uint8_t byte __attribute__((unused))) const {
#if GNSS_HAS_UBLOX
    return !usesPmtk() && (ublox.receivingUbx() || byte==0xb5U);
#else
    return false;
#endif
  }
  void ingest(uint8_t byte,uint32_t now,bool binary __attribute__((unused))) {
#if GNSS_HAS_PMTK
    if (usesPmtk()) {
      adafruit.ingest(byte,now);
      return;
    }
#endif
#if GNSS_HAS_UBLOX
    if (binary) ublox.ingest(byte,now);
    else rmc().ingest(byte,now,ready());
#endif
  }
  bool takeTxByte(uint8_t& byte) {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return adafruit.takeTxByte(byte);
#endif
#if GNSS_HAS_UBLOX
    return ublox.takeTxByte(byte);
#else
    return false;
#endif
  }
  uint32_t baud() const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return adafruit.baud();
#endif
#if GNSS_HAS_UBLOX
    return ublox.baud();
#else
    return 0;
#endif
  }
  uint8_t state() const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return uint8_t(adafruit.state());
#endif
#if GNSS_HAS_UBLOX
    return uint8_t(ublox.state());
#else
    return 0;
#endif
  }
  uint8_t error() const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return uint8_t(adafruit.error());
#endif
#if GNSS_HAS_UBLOX
    return uint8_t(ublox.error());
#else
    return 0;
#endif
  }
  uint32_t badFrames() {
    const uint32_t nmeaBad=rmc().badFrames();
#if GNSS_HAS_UBLOX
    if (!usesPmtk()) return nmeaBad + ublox.badFrames();
#endif
    return nmeaBad;
  }
  const char* model() const {
#if GNSS_HAS_PMTK
    if (usesPmtk()) return adafruit.model();
#endif
#if GNSS_HAS_UBLOX
    return ublox.model();
#else
    return "";
#endif
  }
} receiver;

ReferenceSelector selector;
bool resetPending=true, serialConflict=false, rxReady=false;
uint32_t lastGeneration=0,lastBaud=0,lastReport=0;
uint8_t lastState=255,lastError=255;
bool lastExternal=false, eventRetryPending=false;
uint16_t failureMask=ReferenceFailure::SelectorUnstable | ReferenceFailure::UartUnavailable;
uint32_t eventSequence=0,lastEventFailure=0,evaluationMs=0,lastBadFrames=0,lastInvalidRmc=0;
struct ReferenceEvent {
  uint32_t seq,ms,bad,fractionUs;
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
constexpr uint16_t GRACE_START_MAX_MS = 3500;
constexpr uint16_t GRACE_PROOF_MAX_MS = 7000;
constexpr uint16_t GRACE_RESUME_MAX_MS = 1250;
constexpr uint8_t GRACE_MATCHES = 5;
constexpr uint32_t GRACE_TOLERANCE_US = RMC_RECOVERY_TOLERANCE_MS * 1000UL;
constexpr uint8_t CLEAN_REPORTS_FOR_GRACE = 30;
enum class Grace : uint8_t { None, MissingReport, Candidate, Confirmed };

PpsUtcAssociation ppsUtc;
Grace grace;
uint32_t lastUartEmptyMs, frameMs, frameTick, frameSeq;
uint32_t pulseSeq, pulseTick, pulseMs, anchorSeq, anchorUtc, anchorMs;
uint32_t estimatedSeq, estimatedTick, estimatedUtc, graceFractionUs;
uint32_t reseedSeq, reseedUtc, dirtySeq;
struct TimedRmc {
  RmcReceiver::RmcFrame frame;
  uint32_t seq, tick, completedMs;
};
TimedRmc pendingRmc;
uint32_t ppsDrops, irDrops;
#if GNSS_HAS_UBLOX
uint32_t ubxBadFrames;
#endif
#if ENABLE_TCB_LATENCY_DIAG
uint32_t traceDrops;
#endif
#if ENABLE_BUFFER_DIAGNOSTICS
UartDiagnosticsSnapshot uartBaseline;
#endif
uint8_t cleanReports, reseedReports, graceMatches;
bool frameTimed, utcPending, havePulse, haveAnchor, forceHold, repeatedSlot, pendingFrame;
bool awaitingReport, dirtySlot, estimatePending;

bool usingManagedReference() {
  return selector.stable() && !selector.external();
}

bool integrityUnchanged() {
  const uint32_t pps=captureDroppedPpsEvents(), ir=captureDroppedIrEvents();
  bool same=pps==ppsDrops && ir==irDrops;
  ppsDrops=pps;
  irDrops=ir;
#if GNSS_HAS_UBLOX
  if (!receiver.usesPmtk()) {
    const uint32_t bad=receiver.ublox.badFrames();
    same=same && bad==ubxBadFrames;
    ubxBadFrames=bad;
  }
#endif
#if ENABLE_TCB_LATENCY_DIAG
  const uint32_t trace=captureDroppedTcbLatencyTraceEvents();
  same=same && trace==traceDrops;
  traceDrops=trace;
#endif
#if ENABLE_BUFFER_DIAGNOSTICS
  UartDiagnosticsSnapshot uart;
  if (!uartDiagnosticsSnapshot(1,uart)) return false;
  const bool uartClean=uart.sw==uartBaseline.sw && uart.hw==uartBaseline.hw &&
      uart.fe==uartBaseline.fe && uart.pe==uartBaseline.pe &&
      uart.sw!=UINT16_MAX && uart.hw!=UINT16_MAX && uart.fe!=UINT16_MAX && uart.pe!=UINT16_MAX;
  uartBaseline=uart;
  return same && uartClean;
#else
  return false;
#endif
}

void resetUtc() {
  ppsUtc.reset();
  utcPending=false;
}

void markRmcSlotDirty() {
  cleanReports=0;
  dirtySlot=true;
  dirtySeq=capturePpsSeen();
}

void abortRmcPolicy() {
  if (ppsReferenceStatus()==2U) forceHold=true;
  grace=Grace::None;
  estimatePending=false;
  markRmcSlotDirty();
  awaitingReport=false;
  repeatedSlot=pendingFrame=false;
  resetUtc();
  receiver.rmc().rejectRmc();
}

void resetPpsUtc(uint32_t now) {
  abortRmcPolicy();
  frameTimed=havePulse=haveAnchor=forceHold=dirtySlot=false;
  reseedReports=0;
  lastUartEmptyMs=now-UART_MAX_BACKLOG_MS-1U;
  receiver.rmc().resetRmc();
  (void)integrityUnchanged();
}

bool canStartGrace(uint32_t now) {
  return cleanReports==CLEAN_REPORTS_FOR_GRACE && ppsReferenceStatus()==2U &&
      ppsHealthValid() && !receiver.nativeFailureMask(now) &&
      pulseSeq-anchorSeq==1U && now-anchorMs<=GRACE_START_MAX_MS && !forceHold;
}

void startGrace(uint32_t fractionUs=0) {
  // A later RMC can replace the parser observations before the event is queued.
  graceFractionUs=fractionUs;
  grace=Grace::MissingReport;
  graceMatches=0;
  estimatedSeq=pulseSeq;
  estimatedTick=pulseTick;
  estimatedUtc=anchorUtc+1U;
  estimatePending=false;
  repeatedSlot=false;
  forceHold=true;
  cleanReports=0;
  awaitingReport=false;
  resetUtc();
  receiver.rmc().rejectRmc();
}

bool graceExpired(uint32_t now) {
  if (grace==Grace::Confirmed) return now-anchorMs>GRACE_RESUME_MAX_MS || now-pulseMs>1200U;
  return grace!=Grace::None && now-anchorMs>GRACE_PROOF_MAX_MS;
}

void acceptAssociation(uint32_t second,uint32_t now,bool advancing,bool intact) {
  haveAnchor=true;
  reseedReports=0;
  anchorSeq=pulseSeq;
  anchorUtc=second;
  anchorMs=now;
  receiver.rmc().acceptRmc(second,now,advancing);
  if (advancing && intact && !(dirtySlot && pulseSeq==dirtySeq) &&
      cleanReports<CLEAN_REPORTS_FOR_GRACE) ++cleanReports;
  awaitingReport=false;
  utcPending=ppsUtc.observe(anchorSeq,pulseTick,second,now,MAIN_CLOCK_HZ);
}

void noteIntegrityFault() {
  if (grace!=Grace::None) abortRmcPolicy();
  else markRmcSlotDirty();
}

void observeRmc(const TimedRmc& report, uint32_t now) {
  const auto& rmc=report.frame;
  const uint32_t lag=report.tick-pulseTick;
  if (receiver.nativeFailureMask(now) || !havePulse || report.seq!=pulseSeq || report.seq!=capturePpsSeen() ||
      now-report.completedMs>RMC_MAX_FRAME_MS || now-pulseMs>1200U ||
      lag<PPS_UTC_MIN_MS*TICKS_PER_MS || lag>PPS_UTC_MAX_MS*TICKS_PER_MS) {
    abortRmcPolicy();
    reseedReports=0;
    return;
  }
  const bool intact=integrityUnchanged();
  if (!intact) noteIntegrityFault();
  if (!rmc.wholeActive()) {
    const uint32_t expected=anchorUtc+1U;
    const bool close=(rmc.second==expected && rmc.fraction<=GRACE_TOLERANCE_US) ||
        (expected-rmc.second==1U && rmc.fraction>=1000000UL-GRACE_TOLERANCE_US);
    if (intact && haveAnchor && close && grace==Grace::None && canStartGrace(now)) {
      startGrace(rmc.fraction);
      repeatedSlot=true;
    } else {
      abortRmcPolicy();
      reseedReports=0;
    }
    return;
  }
  if (!haveAnchor) {
    acceptAssociation(rmc.second,report.completedMs,false,intact);
    return;
  }
  const uint32_t edges=pulseSeq-anchorSeq, seconds=rmc.second-anchorUtc;
  // These reports describe verified PPS slots. A duplicate in the already
  // matched slot is harmless, including equivalent zero-fraction spellings.
  if (!edges && !seconds && rmc.parse==RmcParseOutcome::Duplicate) return;
  const uint32_t arrived=report.completedMs;
  if (graceExpired(arrived)) abortRmcPolicy();
  if (grace==Grace::Candidate || grace==Grace::MissingReport) {
    if (intact && graceMatches && edges==uint32_t(graceMatches)+1U &&
        seconds==edges && rmc.parse==RmcParseOutcome::Duplicate) return;
    if (intact && edges==uint32_t(graceMatches)+2U && seconds==edges) {
      grace=Grace::Candidate;
      if (++graceMatches==GRACE_MATCHES) {
        grace=Grace::Confirmed;
        acceptAssociation(rmc.second,arrived,true,intact);
      }
      return;
    }
    if (intact && !graceMatches && edges==1U && !seconds && !repeatedSlot &&
        rmc.parse==RmcParseOutcome::Duplicate) {
      repeatedSlot=true;
      return;
    }
  } else if (grace==Grace::None) {
    if (edges==1U && seconds==1U) {
      acceptAssociation(rmc.second,arrived,true,intact);
      return;
    }
    if (intact && edges==1U && !seconds && rmc.parse==RmcParseOutcome::Duplicate &&
        canStartGrace(now)) {
      startGrace();
      repeatedSlot=true;
      return;
    }
  }

  // A bad report always loses the fast path. Keep the original mapping if
  // it can be verified, even after a long reporting outage. A different
  // mapping needs three consecutive observations and ordinary acquisition.
  abortRmcPolicy();
  if (edges==seconds && edges>1U) {
    acceptAssociation(rmc.second,arrived,false,intact);
    return;
  }
  if (pulseSeq-reseedSeq!=1U || rmc.second-reseedUtc!=1U) reseedReports=0;
  reseedSeq=pulseSeq;
  reseedUtc=rmc.second;
  if (++reseedReports==3U) acceptAssociation(rmc.second,arrived,false,intact);
}

void consumeRmcFrame(uint32_t now) {
  if (receiver.rmc().takeStreamFault() && receiver.ready()) noteIntegrityFault();
  RmcReceiver::RmcFrame rmc;
  if (!receiver.rmc().takeRmcFrame(rmc)) return;
  if (!rmc.timestampKnown() || rmc.status!='A' || !frameTimed || frameSeq!=capturePpsSeen() ||
      now-frameMs>RMC_MAX_FRAME_MS || digitalRead(SOURCE_PIN)==LOW || pendingFrame) {
    abortRmcPolicy();
    reseedReports=0;
    return;
  }
  const TimedRmc report={rmc,frameSeq,frameTick,now};
  if (!havePulse || frameSeq!=pulseSeq) {
    // The PPS ISR may have fired but PPS validation can be blocked in a
    // cooperative raw writer. Queue exactly one immutable, sequence-keyed
    // report. A second frame before validation cancels outstanding evidence.
    pendingRmc=report;
    pendingFrame=true;
  } else observeRmc(report,now);
}

void observeRmcByte(uint8_t byte, uint32_t now) {
  if (byte=='$') {
    frameTimed=now-lastUartEmptyMs<=UART_MAX_BACKLOG_MS;
    frameMs=now;
    if (frameTimed) {
      frameSeq=capturePpsSeen();
      frameTick=tcb0NowCoherentMainLoop();
      frameTimed=frameSeq==capturePpsSeen();
    }
  }
  receiver.ingest(byte,now,false);
  consumeRmcFrame(now);
}

void noteReceiverReadyLoss(bool wasReady, uint32_t now) {
  if (!wasReady || receiver.ready()) return;
  if (!selector.external()) resetPending = true;
  resetPpsUtc(now);
}

void drainRxAt(uint32_t now) {
  const bool wasReady=receiver.ready();
  const bool controlled=usingManagedReference();
  uint8_t budget=32;
  while(budget-- && Serial1.available()>0) {
    const uint8_t byte=(uint8_t)Serial1.read();
    const bool binary=receiver.isUbxByte(byte);
#if GNSS_HAS_UBLOX
    if (binary && !receiver.ublox.receivingUbx() && receiver.rmc().collecting()) {
      receiver.rmc().interruptFrame(receiver.ready());
      if (controlled) consumeRmcFrame(now);
    }
#endif
    if (controlled && !binary) {
      observeRmcByte(byte,now);
    } else {
      receiver.ingest(byte,now,binary);
#if GNSS_HAS_UBLOX
      if (controlled && binary && !receiver.ublox.receivingUbx()) {
        // Invalidate grace at the transaction that established native failure,
        // even if a later packet in the same drain restores the UBX flags.
        consumeRmcFrame(now);
        if (haveAnchor && receiver.nativeFailureMask(now)) abortRmcPolicy();
      }
#endif
    }
  }
  if (Serial1.available()==0) lastUartEmptyMs=now;
  // A startup notice can arrive in the receive-only USB/EEPROM pump.
  // Invalidate buffered UTC evidence without re-entering the writer.
  noteReceiverReadyLoss(wasReady,now);
}

uint16_t evaluateFailureMask(uint32_t now) {
  using namespace ReferenceFailure;
  const uint16_t fail=selector.stable()?0:SelectorUnstable;
  if(serialConflict || !rxReady)return fail | UartUnavailable;
  if(selector.external())return fail | (Tunables::externalPpsQualified?0:ExternalUnqualified);
  const uint16_t native=receiver.nativeFailureMask(now);
  if (native & ReceiverNotReady) return fail | native;
  return fail | native | receiver.rmc().navigationFailureMask(now) |
      (grace!=Grace::None ? ReportingGrace : 0);
}

void captureReferenceChange(uint32_t now) {
  evaluationMs=now;
  lastBadFrames=receiver.badFrames();
  const uint16_t fail=evaluateFailureMask(now);
  const uint8_t state=uint8_t(receiver.state()), error=serialConflict?255:uint8_t(receiver.error());
  const bool external=selector.external();
  lastInvalidRmc=!external && rxReady?receiver.rmc().invalidRmc():0;
  if(fail==failureMask && state==lastState && error==lastError && external==lastExternal)return;
  ++eventSequence;
  if(ReferenceEvent* event=referenceEvents.append()) {
    event->seq=eventSequence;event->ms=now;event->bad=lastBadFrames;
    event->prev=failureMask;event->fail=fail;event->src=external;event->cfg=state;event->err=error;
    // Only the transition into a reporting hold owns its triggering fraction.
    event->fractionUs=(fail & ~failureMask & ReferenceFailure::ReportingGrace) ? graceFractionUs : 0;
    event->observations={};
    // Keep the queued evidence immutable during cooperative UART writes.
    // A full queue leaves these bits pending for a later event or summary.
    event->observations.rxEvidence=receiver.rmc().rxEvidence();
    receiver.rmc().clearRxEvidence();
    if(!external && rxReady)receiver.rmc().readObservations(now,event->observations);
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
      "REF_EVT,v=2,seq=%lu,ms=%lu,prev=%04x,fail=%04x,lost=%lu,src=%u,cfg=%u,err=%u,bad=%lu"
      ",nav_age=%s%lu,step=%s%lu,step_known=%u,rmc=%u,parse=%u,rmc_invalid=%lu,rx=%02x,frac_us=%lu"),
      (unsigned long)event.seq,(unsigned long)event.ms,unsigned(event.prev),unsigned(event.fail),
      (unsigned long)referenceEvents.lost(),unsigned(event.src),unsigned(event.cfg),unsigned(event.err),(unsigned long)event.bad,
      navKnown?"":"-",(unsigned long)(navKnown?data.navAge:1),
      stepNegative?"-":"",(unsigned long)data.stepMagnitude,
      unsigned(stepKnown),unsigned(data.rmcStatus),unsigned(data.rmcParse),(unsigned long)data.rmcInvalid,
      unsigned(data.rxEvidence),(unsigned long)event.fractionUs);
  const bool sent=n>0 && n<int(CSV_PAYLOAD_MAX) &&
      trySendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line);
  releaseFormatBuffer(FORMAT_OWNER);
  return sent;
}

void emitCurrentReferenceStatus() {
  char* line=tryAcquireFormatBuffer(FORMAT_OWNER);
  if(!line)return;
  const int n=REF_SNPRINTF(line,CSV_PAYLOAD_MAX,REF_FORMAT(
      "ref,src=%s,stable=%u,model=%s,baud=%lu,cfg=%u,err=%u,bad=%lu,eligible=%u,pps=%u,pps_health=%u,blocked=%s,external_ok=%u,v=2,ref_fail=%04x,seq=%lu,lost=%lu,ms=%lu,rmc_invalid=%lu,rx=%02x")
#if ENABLE_RMC_STATS
      ",rmc_seen=%lu,frac_seen=%lu,frac_lost=%lu"
#endif
      ,
      selector.external()?"external":"gnss",unsigned(selector.stable()),receiver.model(),
      (unsigned long)receiver.baud(),unsigned(lastState),unsigned(lastError),
      (unsigned long)lastBadFrames,unsigned(referencePpsAllowed()),unsigned(ppsReferenceStatus()),unsigned(ppsHealthValid()),
      Tunables::opticalBlockedHigh?"HIGH":"LOW",unsigned(Tunables::externalPpsQualified),unsigned(failureMask),
      (unsigned long)eventSequence,(unsigned long)referenceEvents.lost(),(unsigned long)evaluationMs,(unsigned long)lastInvalidRmc,unsigned(receiver.rmc().rxEvidence())
#if ENABLE_RMC_STATS
      ,(unsigned long)receiver.rmc().rmcSeen,(unsigned long)receiver.rmc().fracSeen,
      (unsigned long)receiver.rmc().fractions.lost()
#endif
      );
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
#if ENABLE_RMC_STATS
  else if (const auto* event=receiver.rmc().fractions.front()) {
    static bool retry=false;
    static uint32_t lastFailure;
    if (retry && uint32_t(now-lastFailure)<100) return;
    char* line=tryAcquireFormatBuffer(FORMAT_OWNER);
    if (!line) return;
    const int n=snprintf(line,CSV_PAYLOAD_MAX,"RMC_FRAC,1,%lu,%lu,%lu,%lu,%u",
        (unsigned long)event->fractionUs,(unsigned long)receiver.rmc().fractions.lost(),
        (unsigned long)event->utc,(unsigned long)event->ordinal,unsigned(event->status));
    retry=!(n>0 && n<int(CSV_PAYLOAD_MAX) &&
        trySendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line));
    releaseFormatBuffer(FORMAT_OWNER);
    if (retry) lastFailure=now;
    else receiver.rmc().fractions.pop();
  }
#endif
}
}
uint8_t referenceBufferHighWater() { return referenceEvents.highWater(); }
void referenceFrameHighWater(uint16_t& ubxRx,uint8_t& ubxTx,uint8_t& nmeaRx) {
#if GNSS_HAS_UBLOX
  ubxRx=receiver.ublox.rxHighWater();
  ubxTx=receiver.ublox.txHighWater();
#else
  ubxRx=ubxTx=0;
#endif
  nmeaRx=receiver.rmc().rxHighWater();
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
    const bool wasReady=receiver.ready();
    receiver.service(now);
    if (usingManagedReference()) consumeRmcFrame(now);
    noteReceiverReadyLoss(wasReady,now);
    if(lastBaud!=receiver.baud()) {
      lastBaud=receiver.baud();Serial1.end();Serial1.begin(lastBaud);
      resetPpsUtc(now);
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
void referencePpsDiscontinuity() {
  if (!usingManagedReference()) return;
  abortRmcPolicy();
  havePulse=haveAnchor=false;
  reseedReports=0;
  receiver.rmc().resetRmc();
}

bool referenceTakeDisciplineLoss(uint32_t now) {
  if (!usingManagedReference()) return false;
  const uint32_t seen=capturePpsSeen();
  const uint32_t pendingEdges=seen-pulseSeq;
  if (pendingFrame && (seen!=pendingRmc.seq || now-pendingRmc.completedMs>RMC_MAX_FRAME_MS))
    abortRmcPolicy();
  if (grace!=Grace::None &&
      (graceExpired(pendingFrame?pendingRmc.completedMs:now) || pendingEdges>1U || receiver.nativeFailureMask(now) ||
       !ppsHealthValid() || digitalRead(SOURCE_PIN)==LOW || !integrityUnchanged()))
    abortRmcPolicy();
  if (awaitingReport && grace==Grace::None && ppsReferenceStatus()==2U &&
      (pendingEdges || now-pulseMs>PPS_UTC_MAX_MS+RMC_MAX_FRAME_MS)) {
    if (canStartGrace(now) && pendingEdges<=1U && integrityUnchanged())
      startGrace();
    else abortRmcPolicy();
  }
  const bool hold=forceHold;
  forceHold=false;
  // This is a normal foreground checkpoint. The RX-only pump can record
  // evidence reentrantly, but cannot publish status or change discipline.
  captureReferenceChange(now);
  return hold;
}

bool referenceObservePps(uint32_t seq,uint32_t tick,uint32_t now,bool accepted,bool published) {
  if (!usingManagedReference()) return false;
  const bool intact=integrityUnchanged();
  if (!accepted || !published || capturePpsSeen()!=seq ||
      tcb0NowCoherentMainLoop()-tick>1200U*TICKS_PER_MS ||
      (havePulse && seq-pulseSeq!=1U)) {
    referencePpsDiscontinuity();
    return false;
  }
  if (!intact) noteIntegrityFault();
  if (dirtySlot && seq!=dirtySeq) dirtySlot=false;
  havePulse=true;
  pulseSeq=seq;
  pulseTick=tick;
  pulseMs=now;
  bool resume=false;
  if (grace==Grace::Confirmed) {
    resume=seq-anchorSeq==1U && intact && ppsHealthValid() &&
        !receiver.nativeFailureMask(now) && digitalRead(SOURCE_PIN)!=LOW;
    if (resume) {
      grace=Grace::None;
      repeatedSlot=false;
      cleanReports=0;
    } else abortRmcPolicy();
  }
  if (grace!=Grace::None && seq-anchorSeq>uint32_t(graceMatches)+2U) abortRmcPolicy();
  if (pendingFrame) {
    pendingFrame=false;
    observeRmc(pendingRmc,now);
    if (resume && (pulseSeq!=anchorSeq || receiver.rmc().navigationFailureMask(now)))
      return false;
  }
  if (resume) estimatePending=true;
  awaitingReport=grace==Grace::None && !forceHold && receiver.ready() &&
      (!haveAnchor || seq!=anchorSeq);
  return resume;
}

void referencePublishPpsUtc() {
  if (estimatePending) {
    const bool locked=ppsReferenceStatus()==2U;
    if (!locked) estimatePending=false;
    else if (char* line=tryAcquireFormatBuffer(FORMAT_OWNER)) {
      const int length=snprintf(line,CSV_PAYLOAD_MAX,"PPS_UTC_EST,1,%lu,%lu,%lu",
          (unsigned long)estimatedSeq,(unsigned long)estimatedTick,(unsigned long)estimatedUtc);
      if (length>0 && length<int(CSV_PAYLOAD_MAX) &&
          trySendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line))
        estimatePending=false;
      releaseFormatBuffer(FORMAT_OWNER);
    }
  }
  if (!utcPending) return;
  utcPending=false;
  const uint32_t now=platformMillis();
  if (!usingManagedReference() || !havePulse || pulseSeq!=anchorSeq ||
      capturePpsSeen()!=anchorSeq || now-pulseMs>1200U ||
      receiver.nativeFailureMask(now) || digitalRead(SOURCE_PIN)==LOW) {
    resetUtc();
    return;
  }
  char* line=tryAcquireFormatBuffer(FORMAT_OWNER);
  if (!line) return;
  const int length=snprintf(line,CSV_PAYLOAD_MAX,"PPS_UTC,1,%lu,%lu,%lu",
      (unsigned long)anchorSeq,(unsigned long)pulseTick,(unsigned long)anchorUtc);
  if (length>0 && length<int(CSV_PAYLOAD_MAX))
    trySendStatusFromOwnedBuffer(FORMAT_OWNER,StatusCode::ProgressUpdate,line);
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
