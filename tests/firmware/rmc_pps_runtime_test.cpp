// Production parser, reference adapter, PPS processing and discipliner.
// Only hardware I/O is substituted.
#include <cassert>
#include <deque>
#include <string>
#include <vector>
#include "Config.h"
#include "EEPROMConfig.h"
#include "DiagnosticEventQueue.h"
#include "FreqDiscipliner.h"
#include "PendulumCapture.h"
#include "PendulumProtocol.h"
#include "PpsDiagnostics.h"
#include "PpsEdgeFilter.h"
#include "PpsFreshness.h"
#include "ReferenceDiagnostics.h"
#include "SerialParser.h"
#include "TimingReference.h"
#include "UartDiagnostics.h"

static uint32_t now, seen, edgeMs, tick, ppsDrops, irDrops, traceDrops, afterRawDelay;
static uint8_t selectorPin;
static bool publishRaw, uartAvailable, publishReferenceEvents=true;
static bool publishFractions=true;
static std::deque<PpsCapture> captures;
static std::deque<uint8_t> incoming;
static std::string outgoing, duringRaw;
static uint16_t uartErrors;
static std::vector<CanonicalPpsSample> raw;
static std::vector<std::string> status;
static char format[CSV_LINE_MAX];

FakeSerial Serial, Serial1;
UartRegisters USART1{USART_TXCIF_bm};
void FakeSerial::begin(unsigned long) {}
void FakeSerial::end() { incoming.clear(); }
int FakeSerial::available() { return incoming.size(); }
int FakeSerial::availableForWrite() { return SERIAL_TX_BUFFER_SIZE-1; }
int FakeSerial::read() { const auto b=incoming.front(); incoming.pop_front(); return b; }
size_t FakeSerial::write(uint8_t b) { outgoing+=char(b); return 1; }
void pinMode(uint8_t,uint8_t) {}
int digitalRead(uint8_t) { return selectorPin; }
uint32_t platformMillis() { return now; }
uint32_t capturePpsSeen() { return seen; }
uint32_t tcb0NowCoherentMainLoop() { return tick+(now-edgeMs)*(MAIN_CLOCK_HZ/1000U); }
uint32_t captureDroppedPpsEvents() { return ppsDrops; }
uint32_t captureDroppedIrEvents() { return irDrops; }
uint32_t captureDroppedTcbLatencyTraceEvents() { return traceDrops; }
bool uartDiagnosticsSnapshot(uint8_t instance,UartDiagnosticsSnapshot& sample) {
  assert(instance==1);
  sample={0,0,uartErrors,0,0,0};
  return uartAvailable;
}
void periodAssemblerReset() {}
void captureResetAndReinit() { captures.clear(); seen=0; }
void captureDiscardPendingPps() { captures.clear(); }
bool captureTryPopPps(PpsCapture* cap) {
  if (captures.empty()) return false;
  *cap=captures.front();
  captures.pop_front();
  return true;
}
bool sendCanonicalPpsSample(const CanonicalPpsSample& cap) {
  raw.push_back(cap);
  if (!duringRaw.empty()) {
    ++now; // The foreground writer can straddle a millisecond tick.
    incoming.insert(incoming.end(),duringRaw.begin(),duringRaw.end());
    while (!incoming.empty()) referenceDrainRx();
    duringRaw.clear();
    now+=afterRawDelay;
    afterRawDelay=0;
  }
  return publishRaw;
}
char* tryAcquireFormatBuffer(FormatBufferOwner) { return format; }
void releaseFormatBuffer(FormatBufferOwner) {}
bool trySendStatusFromOwnedBuffer(FormatBufferOwner,StatusCode,char* line) {
  if (!publishFractions && std::string(line).find("RMC_FRAC,")==0) return false;
  if (!publishReferenceEvents && std::string(line).find("REF_EVT,")==0) return false;
  status.emplace_back(line);
  return true;
}
void sendStatusFromOwnedBuffer(FormatBufferOwner,StatusCode,char* line,EmissionReliability) {
  status.emplace_back(line);
}
void sendStatus(StatusCode,const char*,EmissionReliability) {}
void emitMetadataNow() {}
void emitStartupNow() {}

uint8_t validPpsCheckpoints() { return 0; }
uint32_t loadPpsCheckpointHz() { return 0; }
bool savePpsCheckpointHz(uint32_t) { assert(false); return false; }

#include "pps_runtime_under_test.inc"

static std::string sentence(const std::string& fields) {
  uint8_t checksum=0;
  for (char c:fields) checksum^=uint8_t(c);
  const char* hex="0123456789ABCDEF";
  return "$"+fields+"*"+hex[checksum>>4]+hex[checksum&15]+"\r\n";
}
static std::string rmc(unsigned seconds,char active='A',const char* fraction=".000",
                       const char* date="121226") {
  char time[7];
  snprintf(time,sizeof(time),"%06u",120000U+100U*(seconds/60U)+seconds%60U);
  return sentence(std::string("GPRMC,")+time+fraction+","+active+
                  ",5100,N,00000,E,0,0,"+date+",,,A");
}
static void run() {
  referenceService();
  if (referenceConsumeReset()) resetPpsRuntimeAfterSettingsChange();
  process_pps(8);
  referencePublishPpsUtc();
}
static void inject(const std::string& bytes,bool pumpOnly=false) {
  incoming.insert(incoming.end(),bytes.begin(),bytes.end());
  while (!incoming.empty()) {
    if (pumpOnly) referenceDrainRx();
    else run();
  }
}
#if GNSS_HAS_UBLOX
static uint32_t nativeTow;
static void put32(std::string& bytes,size_t at,uint32_t value) {
  for (unsigned i=0;i<4;++i) bytes[at+i]=char(value>>(8U*i));
}
static std::string ubx(uint8_t cls,uint8_t id,const std::string& payload={}) {
  std::string wire={char(0xb5),char(0x62),char(cls),char(id),char(payload.size()),0};
  wire+=payload;
  uint8_t a=0,b=0;
  for (size_t i=2;i<wire.size();++i) { a+=uint8_t(wire[i]); b+=a; }
  wire+=char(a);
  wire+=char(b);
  return wire;
}
static std::string nativePulse(uint32_t tow,bool valid=true) {
  std::string pulse(16,0);
  put32(pulse,0,tow);
  pulse[14]=valid?3:0x23;
  return ubx(13,1,pulse);
}
static void nativeObservations() {
  nativeTow+=1000U;
  std::string nav(92,0);
  put32(nav,0,nativeTow);
  nav[11]=7;
  nav[20]=3;
  nav[21]=1;
  // This checksum-valid NMEA text is inside the native binary payload. If
  // framed as NMEA it would look like a bad RMC on every PPS and veto grace.
  nav.replace(35,rmc(0,'V').size(),rmc(0,'V'));
  inject(ubx(1,7,nav)+nativePulse(nativeTow));
  outgoing.clear();
}
static std::string takeUbx() {
  for (unsigned i=0;i<10;++i) {
    if (outgoing.size()>=6 && outgoing.size()>=uint8_t(outgoing[4])+8U) break;
    run();
  }
  assert(outgoing.size()>=8 && uint8_t(outgoing[0])==0xb5U && outgoing[1]==0x62);
  const auto size=uint8_t(outgoing[4])+8U;
  assert(outgoing.size()>=size);
  auto packet=outgoing.substr(0,size);
  outgoing.erase(0,size);
  assert(packet==ubx(packet[2],packet[3],packet.substr(6,size-8)));
  return packet;
}
static void configureUbx() {
  const char* model[]={"","NEO-M8T","NEO-F10T","MAX-M10S","ZED-F9T","","MOD=MAX-M8Q-0"};
  assert(takeUbx()==ubx(10,4));
  std::string version(70,0);
  version.replace(40,std::char_traits<char>::length(model[GNSS_TARGET]),model[GNSS_TARGET]);
  inject(ubx(10,4,version));
  constexpr bool legacy = GNSS_TARGET == GNSS_TARGET_NEO_M8T || GNSS_TARGET == GNSS_TARGET_MAX_M8Q;
  // The first NAV-PVT poll confirms that all configuration readbacks completed.
  for (unsigned step=0;;++step) {
    auto setting=takeUbx();
    if (setting==ubx(1,7)) break;
    assert(step<64); // Bound a broken commissioning loop.
    if (legacy && setting == ubx(6,0,std::string(1,1))) {
      assert(step == (GNSS_TARGET == GNSS_TARGET_NEO_M8T ? 2U : 1U));
      std::string port(20,0);
      port[0]=1;
      put32(port,8,9600);
      inject(ubx(6,0,port));
      setting=takeUbx();
    }
    assert(setting[2]==6);
    const auto id=setting[3];
    inject(ubx(5,1,std::string({6,id})));
    auto poll=takeUbx();
    assert(poll[2]==6);
    std::string reply=setting.substr(6,uint8_t(setting[4]));
    if (!legacy) {
      assert(uint8_t(id)==0x8a && uint8_t(poll[3])==0x8b);
      reply[0]=1;
      reply[1]=0;
    } else if (id==1) {
      assert(reply.size()==3);
      reply=std::string({reply[0],reply[1],0,reply[2],0,0,0,0});
    }
    inject(ubx(6,poll[3],reply));
  }
  outgoing.clear();
}
#endif

static void report(unsigned second,uint32_t lag=320,uint8_t active='A',const char* fraction=".000") {
  now=edgeMs+lag;
  run();
  inject(rmc(second,active,fraction));
}
static void edge(uint32_t offset=1000U,int32_t tickOffset=0,uint32_t processingDelay=0) {
  edgeMs+=offset;
  now=edgeMs+processingDelay;
  tick+=offset*(MAIN_CLOCK_HZ/1000U)+tickOffset;
  PpsCapture cap{};
  cap.seq=++seen;
  cap.edge32=tick;
#if CPS_HAS_CAPTURE_DIAGNOSTICS || ENABLE_RESTART_BREADCRUMBS
  cap.now32=tick+123U;
#endif
#if CPS_HAS_CAPTURE_DIAGNOSTICS
  cap.cap16=uint16_t(tick);
  cap.latency16=123U;
#endif
  captures.push_back(cap);
  const size_t before=raw.size();
  run();
  assert(raw.size()==before+1U && raw.back().seq==cap.seq && raw.back().edge_tcb0==cap.edge32);
#if CPS_HAS_CAPTURE_DIAGNOSTICS
  assert(raw.back().now32==cap.now32 && raw.back().cap16==cap.cap16 && raw.back().latency16==123U);
#endif
#if GNSS_HAS_UBLOX
  nativeObservations();
#endif
}
static void slot(unsigned second) { edge(); report(second); }
static void request(const char* frame) {
  for (unsigned i=0;i<10 && outgoing.find('\n')==std::string::npos;++i) run();
  assert(outgoing==sentence(frame));
  outgoing.clear();
}
static void setup(uint32_t start=10000U) {
  selectorPin=HIGH;
  now=edgeMs=start;
  tick=UINT32_MAX-15000000U;
  incoming.clear(); outgoing.clear(); duringRaw.clear();
  raw.clear(); status.clear();
  ppsDrops=irDrops=traceDrops=uartErrors=afterRawDelay=0;
  publishRaw=uartAvailable=publishReferenceEvents=true;
  resetRuntimeStateAfterTunablesChange();
  startup_output_ready=true;
  Tunables::receiverProfile=GNSS_TARGET;
  Tunables::receiverTimingMode=0;
  referenceBegin();
  now+=31;
  run();
#if GNSS_HAS_UBLOX
  nativeTow=0;
  configureUbx();
#else
  request("PMTK605");
  inject(sentence("PMTK705,AXN_2.10_3339_2012072601,5223,PA6H,1.0"));
  request("PMTK314,0,1,0,0,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0");
  inject(sentence("PMTK001,314,3"));
  request("PMTK414");
  inject(sentence("PMTK514,0,1,0,0,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0"));
  request("PMTK220,1000");
  inject(sentence("PMTK001,220,3"));
#endif
}
static unsigned labels() {
  unsigned count=0;
  for (const auto& line:status) if (line.find("PPS_UTC,1,")==0) ++count;
  return count;
}
static std::string estimate() {
  for (const auto& line:status) if (line.find("PPS_UTC_EST,1,")==0) return line;
  return "";
}
static bool grace() { return referenceFailureMask() & ReferenceFailure::ReportingGrace; }
static void assertGraceEventFractions(size_t first, unsigned fraction) {
  unsigned entries=0, exits=0;
  for (size_t i=first;i<status.size();++i) {
    const auto& line=status[i];
    if (line.find("REF_EVT,v=2,")!=0) continue;
    const auto prev=line.find(",prev="), fail=line.find(",fail=");
    assert(prev!=std::string::npos && fail!=std::string::npos);
    const bool wasGrace=std::stoul(line.substr(prev+6),nullptr,16) & ReferenceFailure::ReportingGrace;
    const bool isGrace=std::stoul(line.substr(fail+6),nullptr,16) & ReferenceFailure::ReportingGrace;
    const bool entered=!wasGrace && isGrace;
    entries+=entered;
    exits+=wasGrace && !isGrace;
    const auto field=line.find(",frac_us=");
    assert(field!=std::string::npos);
    const auto end=line.find(',',field+1);
    assert(line.substr(field,end-field)==",frac_us="+std::to_string(entered?fraction:0));
  }
  assert(entries==1U && exits==1U);
}
static void warm(uint32_t start=10000U,uint32_t lastLag=320U) {
  setup(start);
  for (unsigned s=0;s<70;++s) {
    slot(s);
    if (s<60) assert(gpsStatus!=GpsStatus::LOCKED && !grace());
  }
  edge(); report(70,lastLag);
  assert(gpsStatus==GpsStatus::LOCKED && !grace() && ppsHealthValid());
}
static void establishCandidate() {
  edge();
  report(70); // The prior epoch against a new physical PPS is a missing report.
  assert(grace() && gpsStatus==GpsStatus::HOLDOVER);
  edge(); report(72);
  assert(grace() && gpsStatus==GpsStatus::HOLDOVER && ppsHealthValid());
}

int main() {
  // Default profile and an incompatible saved model both leave the receiver
  // silent while the managed GNSS selection stays ineligible.
  selectorPin=HIGH;
  for (const uint8_t profile:{0U,GNSS_HAS_PMTK?1U:5U}) {
    Tunables::receiverProfile=profile;
    referenceBegin();
    now+=30U;
    run();
    assert(outgoing.empty() && !referencePpsAllowed());
  }

  warm();
  auto fractionRows=[]() {
    std::vector<std::string> rows;
    for (const auto& line:status) if (line.find("RMC_FRAC,")==0) rows.push_back(line);
    return rows;
  };
  assert(fractionRows().empty());
  emitReferenceStatus();
#if ENABLE_RMC_STATS
  assert(status.back().find(",rmc_seen=71,frac_seen=0,frac_lost=0")!=std::string::npos);
  // An outlier fails timing validation but must survive serial backpressure.
  publishFractions=false;
  edge(); report(71,320,'A',".1234");
  for (int i=0;i<5;++i) run();
  assert(!grace() && fractionRows().empty());
  publishFractions=true;
  now+=100;
  run();
  assert(fractionRows().size()==1);
  inject(rmc(71,'A',".1234")+rmc(72,'A',".000001")+rmc(73,'V',".9999"),true);
  assert(fractionRows().size()==1); // No formatting on the receive-only path.
  for (int i=0;i<10;++i) run();
  assert((fractionRows()==std::vector<std::string>{
      "RMC_FRAC,1,123400,0,850392071,72,65","RMC_FRAC,1,123400,0,850392071,73,65",
      "RMC_FRAC,1,1,0,850392072,74,65","RMC_FRAC,1,999900,0,850392073,75,86"}));
  inject(rmc(74,'A',".001")+rmc(75,'A',".002")+rmc(76,'A',".003")+rmc(77,'A',".004"),true);
  for (int i=0;i<10;++i) run();
  assert(fractionRows().size()==7 && fractionRows().back()=="RMC_FRAC,1,3000,1,850392076,78,65");
  inject(rmc(78,'A',".0000001")+rmc(79,'A',"")+rmc(80,'A',".0000"));
  emitReferenceStatus();
  assert(status.back().find(",rmc_seen=81,frac_seen=8,frac_lost=1")!=std::string::npos);
#else
  assert(status.back().find(",rmc_seen=")==std::string::npos);
  edge(); report(71,320,'A',".1234");
  for (int i=0;i<5;++i) run();
  assert(fractionRows().empty());
#endif
  warm();
  unsigned before=labels();
  report(70,440,'A',".0");
  assert(!grace() && gpsStatus==GpsStatus::LOCKED && labels()==before);
#if !ENABLE_BUFFER_DIAGNOSTICS
  // The stock UART core can lock, but cannot certify a clean reporting gap.
  edge();
  report(70);
  assert(!grace() && gpsStatus==GpsStatus::HOLDOVER && !referencePpsAllowed());
  return 0;
#endif
  auto firstEvent=status.size();
  establishCandidate();
  const uint32_t held=gFreqDiscipliner.applied(), fast=gFreqDiscipliner.fast();
  assert(raw.back().gps_status==GpsStatus::HOLDOVER && labels()==before);
  edge(1000,512); report(73);
  assert(grace() && gpsStatus==GpsStatus::HOLDOVER && referencePpsAllowed()==false);
  assert(gFreqDiscipliner.applied()==held && gFreqDiscipliner.fast()==fast && labels()==before);
  const auto estimated=raw[raw.size()-3];
  for (unsigned s=74;s<=76;++s) {
    slot(s);
    assert(grace() && gpsStatus==GpsStatus::HOLDOVER && estimate().empty());
  }
  edge();
  assert(!grace() && raw.back().gps_status==GpsStatus::HOLDOVER && gpsStatus==GpsStatus::LOCKED);
  assert(estimate()=="PPS_UTC_EST,1,"+std::to_string(estimated.seq)+","+
      std::to_string(estimated.edge_tcb0)+",850392071");
  report(77);
  assertGraceEventFractions(firstEvent,0);
  assert(labels()==before);
  slot(78);
  assert(raw.back().gps_status==GpsStatus::LOCKED && labels()==before+1);

  // A near-boundary fraction can consume the one reporting exception.
  // The captured slot and UTC second are identified without rounding that RMC.
  for (bool early:{false,true}) {
    warm(UINT32_MAX-75000U);
    before=labels();
    firstEvent=status.size();
    // Retry the early event after the next report changes the parser's observations.
    publishReferenceEvents=!early;
    edge(); report(early?70:71,320,'A',early?".9999":".001");
    auto skipped=raw.back();
    assert(grace() && gpsStatus==GpsStatus::HOLDOVER && estimate().empty());
    for (unsigned second=72;second<=76;++second) {
      slot(second);
      if (second==72U) publishReferenceEvents=true;
      assert(grace() && gpsStatus==GpsStatus::HOLDOVER &&
          labels()==before && estimate().empty());
    }
    edge();
    assert(gpsStatus==GpsStatus::LOCKED && raw.back().gps_status==GpsStatus::HOLDOVER);
    assert(estimate().find("PPS_UTC_EST,1,"+std::to_string(skipped.seq)+","+
        std::to_string(skipped.edge_tcb0)+",")==0);
    run();
    assertGraceEventFractions(firstEvent,early?999900U:1000U);
  }

#if GNSS_HAS_UBLOX
  // A native TP fault and its recovery behind the same software input drain
  // must veto the shared RMC fast path. Physical PPS checks remain healthy.
  warm();
  establishCandidate();
  nativeTow+=2U;
  inject(nativePulse(nativeTow-1U,false)+nativePulse(nativeTow),true);
  run();
  assert(!grace() && gpsStatus==GpsStatus::HOLDOVER && ppsHealthValid());
  slot(73);
  edge();
  assert(gpsStatus!=GpsStatus::LOCKED);

  // Once binary sync interrupts an unfinished RMC, the receive-only writer
  // must veto confirmation without waiting for the rest of the UBX packet.
  warm();
  establishCandidate();
  slot(73);
  duringRaw=std::string("$GPRMC,1")+char(0xb5);
  edge(1000,0,45);
  assert(!grace() && gpsStatus!=GpsStatus::LOCKED);
  return 0;
#endif

  // An out-of-tolerance fraction or another incomplete slot loses recovery.
  for (bool inside:{false,true}) {
    warm();
    edge(); report(70,320,'A',inside?".999":".998");
    assert(grace()==inside && gpsStatus==GpsStatus::HOLDOVER);
    if (inside) { slot(72); edge(); }
    edge(); report(74);
    assert(!grace() && estimate().empty() && gpsStatus!=GpsStatus::LOCKED);
  }

  // Silent slots use the same five-match path and deadline.
  warm(UINT32_MAX-75000U);
  firstEvent=status.size();
  edge();
  for (unsigned second=72;second<=76;++second) {
    slot(second);
    assert(grace() && gpsStatus==GpsStatus::HOLDOVER);
  }
  edge();
  assert(gpsStatus==GpsStatus::LOCKED && !estimate().empty());
  run();
  assertGraceEventFractions(firstEvent,0);

  // The configured holdover limit is measured from the original loss,
  // even when the proof is timely and millis wraps before the resume edge.
  const auto originalHoldover=Tunables::ppsHoldoverMs;
  for (uint16_t holdover:{2000U,5679U,5680U}) {
    Tunables::ppsHoldoverMs=holdover;
    warm(UINT32_MAX-73000U);
    establishCandidate();
    for (unsigned second=73;second<=76;++second) slot(second);
    edge();
    assert(!grace() && raw.back().gps_status!=GpsStatus::LOCKED);
    const bool resumed=holdover==5680U;
    assert((gpsStatus==GpsStatus::LOCKED)==resumed && estimate().empty()!=resumed);
    report(77);
    slot(78);
    assert((gpsStatus==GpsStatus::LOCKED)==resumed);
  }
  Tunables::ppsHoldoverMs=originalHoldover;

  // Exactly 30 consecutive matched seconds after resumption renew eligibility.
  for (unsigned clean:{29U,30U}) {
    warm(); establishCandidate();
    for (unsigned s=73;s<=76;++s) slot(s);
    for (unsigned s=77;s<77+clean;++s) slot(s);
    assert(gpsStatus==GpsStatus::LOCKED);
    edge(); report(76+clean);
    assert(grace()==(clean==30U) && gpsStatus==GpsStatus::HOLDOVER);
  }

  for (unsigned fault=0;fault<13;++fault) {
#if !ENABLE_TCB_LATENCY_DIAG
    if (fault==11) continue;
#endif
    warm(); establishCandidate();
    before=labels();
    switch (fault) {
      case 0: edge(400); break; // Early PPS after the previous report at +320 ms.
      case 1: now=edgeMs+2400U; run(); break; // Stale ISR and processing.
      case 2: ++ppsDrops; run(); break;
      case 3: ++uartErrors; run(); break;
      case 4: uartAvailable=false; run(); break;
      case 5: edge(); report(73,320,'V'); break;
      case 6: edge(); report(73,320,'A',".125"); break;
      case 7: edge(); report(99); break; // Unmatched step.
      case 8: edge(); report(69); break; // Backward step.
      case 9: publishRaw=false; edge(); break;
      case 10: inject(sentence("PMTK010,001"),true); run(); break;
      case 11: ++traceDrops; run(); break;
      case 12: selectorPin=LOW; run(); selectorPin=HIGH; run(); break;
    }
    assert(!grace() && gpsStatus!=GpsStatus::LOCKED && labels()==before);
  }

  warm();
  edge();
  now=edgeMs+320U;
  run();
  inject(rmc(71,'A',".000","311299")); // Unmatched plausible-format future date.
  report(71,440);
  assert(!grace() && gpsStatus==GpsStatus::HOLDOVER);
  edge();
  assert(gpsStatus==GpsStatus::ACQUIRING);
  report(72);
  for (unsigned second=73;second<132;++second) {
    slot(second);
    assert(gpsStatus!=GpsStatus::LOCKED);
  }
  slot(132);
  assert(gpsStatus==GpsStatus::LOCKED);

  warm();
  for (unsigned second=71;second<=330;++second) {
    edge();
    report(second,320,'V');
  }
  report(330,440);
  slot(331);
  assert(referencePpsAllowed() && gpsStatus!=GpsStatus::LOCKED);
  for (unsigned second=332;second<=335;++second) {
    edge();
    now=edgeMs+320;
    run();
    inject(rmc(second,'A',".000","131226"));
  }
  assert(referencePpsAllowed() && gpsStatus!=GpsStatus::LOCKED);
  edge();
  assert(gpsStatus==GpsStatus::ACQUIRING);

  // Deadline is measured from frame completion, not delayed PPS validation.
  warm(); edge(); report(70);
  duringRaw=rmc(72); afterRawDelay=180U;
  edge(1000,0,49);
  assert(grace() && gpsStatus==GpsStatus::HOLDOVER);
  edge(); report(73,301);
  assert(grace() && gpsStatus==GpsStatus::HOLDOVER);
  for (unsigned s=74;s<=76;++s) slot(s);
  edge();
  assert(gpsStatus==GpsStatus::LOCKED && !estimate().empty());

  // A counter increment and a normal RMC on the same PPS slot cannot
  // contribute a clean second toward replenishing the grace allowance.
  warm(); establishCandidate();
  for (unsigned s=73;s<=77;++s) slot(s);
  ++uartErrors;
  slot(78);
  for (unsigned s=79;s<108;++s) slot(s);
  edge(); report(107);
  assert(!grace() && gpsStatus==GpsStatus::HOLDOVER);

  // The PPS that first completes acquisition already defines an expected
  // RMC slot. Missing it can start grace only after the status became locked.
  setup();
  unsigned firstLocked=0;
  for (;firstLocked<75;++firstLocked) {
    edge();
    if (gpsStatus==GpsStatus::LOCKED) break;
    report(firstLocked);
    assert(!grace());
  }
  assert(firstLocked>=60U && firstLocked<75U);
  edge();
  assert(raw.back().gps_status==GpsStatus::HOLDOVER && grace());
  report(firstLocked+1U);

  // A good report queued by the raw writer waits for physical validation.
  warm();
  duringRaw=rmc(71);
  edge(1000,0,45);
  assert(referencePpsAllowed() && gpsStatus==GpsStatus::LOCKED);

  // A writer delay can expire a capture after its pre-edge row is emitted.
  warm();
  before=labels();
  duringRaw=rmc(71);
  afterRawDelay=2300U;
  edge(1000,0,45);
  assert(raw.back().gps_status==GpsStatus::LOCKED);
  assert(!pps_primed && !gPpsValidator.isValid() && labels()==before);

  // An invalid and valid report received in one raw-output pump cannot erase
  // the invalid frame, resume fast, or change the pre-edge raw record.
  warm(); establishCandidate();
  for (unsigned s=73;s<=76;++s) slot(s);
  duringRaw=rmc(77,'V')+rmc(77);
  edge(1000,0,45);
  assert(raw.back().gps_status==GpsStatus::HOLDOVER);
  assert(!grace() && gpsStatus!=GpsStatus::LOCKED && estimate().empty());
}
