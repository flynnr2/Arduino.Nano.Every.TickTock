#include "TimingReference.h"
#include "ReferenceDiagnostics.h"
#include "SerialParser.h"
#include <cassert>
#include <deque>
#include <vector>
#include <cstring>
#include <string>
FakeSerial Serial, Serial1;
UartRegisters USART1{USART_TXCIF_bm};
static uint32_t uartBaud;
static std::deque<uint8_t> incoming;
static std::vector<uint8_t> outgoing;
static uint32_t now=0;
static unsigned millisReads=0;
static int pinLevel=HIGH, rxCount=0, txCount=0, starts=0, writable=SERIAL_TX_BUFFER_SIZE-1;
static int pinReads=0, formatCalls=0, statusCalls=0;
void FakeSerial::begin(unsigned long baud) { ++starts; uartBaud=baud; }
void FakeSerial::end() {}
int FakeSerial::available() { return incoming.size(); }
int FakeSerial::availableForWrite() { return writable; }
int FakeSerial::read() { ++rxCount; int v=incoming.front();incoming.pop_front();return v; }
size_t FakeSerial::write(uint8_t b) { ++txCount;outgoing.push_back(b);return 1; }
void pinMode(uint8_t pin,uint8_t mode) { assert(pin==3&&mode==INPUT); }
int digitalRead(uint8_t pin) { assert(pin==3); ++pinReads; return pinLevel; }
uint8_t ppsReferenceStatus() { return 0; }
bool ppsHealthValid() { return false; }
uint32_t platformMillis() { ++millisReads;return now; }
static uint32_t captureSeq, captureTick, captureMs;
uint32_t capturePpsSeen() { return captureSeq; }
uint32_t tcb0NowCoherentMainLoop() { return captureTick + (now - captureMs) * 16000U; }
namespace Tunables {
uint8_t opticalBlockedHigh=1,receiverProfile=0,receiverTimingMode=0,externalPpsQualified=0;
uint32_t surveyMinSeconds=60,positionAccuracyCm=100;
int32_t fixedXcm=1,fixedYcm=2,fixedZcm=3;
}
static char buffer[CSV_PAYLOAD_MAX];
static bool formatterAvailable=true, eventWriterAvailable=true;
static int eventAttempts=0;
static std::vector<std::string> events, statuses;
char* tryAcquireFormatBuffer(FormatBufferOwner) {++formatCalls;return formatterAvailable?buffer:nullptr;}
void releaseFormatBuffer(FormatBufferOwner) {}
void sendStatusFromOwnedBuffer(FormatBufferOwner,StatusCode,char* line,EmissionReliability) {++statusCalls;statuses.emplace_back(line);}
bool trySendStatusFromOwnedBuffer(FormatBufferOwner,StatusCode,char* line) {
 ++eventAttempts;
 if(!eventWriterAvailable)return false;
 ++statusCalls;events.emplace_back(line);return true;
}
void sendStatus(StatusCode,const char*,EmissionReliability) {++statusCalls;}
static void service(uint32_t t) {
 now=t;rxCount=txCount=0;millisReads=0;referenceService();
 assert(rxCount<=32&&txCount<=16&&millisReads==1);
 assert(referencePpsAllowed()==(referenceFailureMask()==0));
}
static std::string key(const std::string& line,const std::string& name) {
 const std::string prefix=","+name+"=";
 const auto found=line.find(prefix);assert(found!=std::string::npos);
 const auto start=found+prefix.size();return line.substr(start,line.find(',',start)-start);
}
using Bytes=std::vector<uint8_t>;
static Bytes frame(uint8_t cls,uint8_t id,const Bytes& payload) {
 Bytes v={0xb5,0x62,cls,id,uint8_t(payload.size()),uint8_t(payload.size()>>8)};
 v.insert(v.end(),payload.begin(),payload.end());uint8_t a=0,b=0;
 for(size_t i=2;i<v.size();++i){a+=v[i];b+=a;}v.push_back(a);v.push_back(b);return v;
}
static void inject(const Bytes& bytes) { for(uint8_t b:bytes)incoming.push_back(b);while(!incoming.empty())service(++now); }
static Bytes request() {
 while(outgoing.size()<6 || outgoing.size()<size_t(outgoing[4])+size_t(outgoing[5])*256+8) service(++now);
 const size_t n=size_t(outgoing[4])+size_t(outgoing[5])*256+8;
 Bytes result(outgoing.begin(),outgoing.begin()+n);outgoing.erase(outgoing.begin(),outgoing.begin()+n);return result;
}
static Bytes nmea(const std::string& content) {
 uint8_t sum=0;for(char c:content)sum^=uint8_t(c);const char* hex="0123456789ABCDEF";
 const std::string sentence="$"+content+"*"+hex[sum>>4]+hex[sum&15]+"\r\n";
 return Bytes(sentence.begin(),sentence.end());
}
static Bytes nmeaRequest() {
 for(unsigned tries=0;tries<1000;++tries) {
  for(size_t i=0;i<outgoing.size();++i) if(outgoing[i]=='\n') {
   Bytes result(outgoing.begin(),outgoing.begin()+i+1);outgoing.erase(outgoing.begin(),outgoing.begin()+i+1);return result;
  }
  service(++now);
 }
 assert(false);return {};
}
static void put(Bytes& p,size_t i,uint32_t v){for(int j=0;j<4;++j)p[i+j]=v>>(8*j);}
static void nav(uint32_t tow,bool good=true) {Bytes p(92);put(p,0,tow);p[11]=7;p[20]=3;p[21]=good;put(p,12,100);inject(frame(1,7,p));}
static void pulse(uint32_t tow,bool good=true) {Bytes p(16);put(p,0,tow);p[14]=good?3:0x23;inject(frame(13,1,p));}
int main() {
 // EEPROM migration runs before UART/timebase setup: the cooperative hook must
 // be a no-op until referenceBegin has safely claimed and initialized Serial1.
 incoming.assign(20,0);referenceDrainRx();
 assert(rxCount==0 && txCount==0 && starts==0 && incoming.size()==20);
 incoming.clear();
#if !ENABLE_GNSS_CONTROL
 Tunables::receiverProfile=5;
 referenceBegin();referenceService();
 assert(starts==0 && rxCount==0 && txCount==0 && events.empty());
 assert(referencePpsAllowed() && !referenceConsumeReset());
 return 0;
#elif defined(TEST_CONFLICT)
 Tunables::receiverProfile=1;Tunables::externalPpsQualified=1;pinLevel=LOW;
 referenceBegin();assert(starts==0);incoming.assign(100,0);referenceDrainRx();assert(rxCount==0);service(31);
 assert(!referencePpsAllowed() && starts==0 && rxCount==0 && txCount==0);
 assert(referenceFailureMask()==ReferenceFailure::UartUnavailable);
 service(32);service(33);
 assert(events.size()==2 && key(events[0],"fail")=="0003" && key(events[1],"fail")=="0002");
 assert(key(events[1],"err")=="255" && key(events[1],"src")=="1" && key(events[1],"nav_age")=="-1");
 assert(key(events[1],"step")=="0" && key(events[1],"step_known")=="0");
 service(5000);assert(statuses.size()==1);
 assert(key(statuses.back(),"ref_fail")=="0002");
 return 0;
#else
 // No source is trusted at startup or simply because pulses might arrive.
 referenceBegin(); assert(!referencePpsAllowed());referenceConsumeReset();service(30);assert(!referencePpsAllowed());
 // The external source requires explicit qualification and a stable selector.
 pinLevel=LOW;service(31);assert(!referencePpsAllowed());service(61);assert(!referencePpsAllowed());
 Tunables::externalPpsQualified=1;TunableConfig a{},b{};b.externalPpsQualified=1;referenceSettingsChanged(a,b);assert(!referencePpsAllowed());service(90);assert(!referencePpsAllowed());service(91);assert(referencePpsAllowed());referenceConsumeReset();
 // Any bounce immediately stops admission; returning to the same position still needs debounce.
 pinLevel=HIGH;service(92);assert(!referencePpsAllowed());pinLevel=LOW;service(93);assert(!referencePpsAllowed());service(122);assert(!referencePpsAllowed());service(123);assert(referencePpsAllowed());
 // A deliberate switch to unconfigured GNSS never fails over to external PPS.
 pinLevel=HIGH;service(124);assert(!referencePpsAllowed());service(154);assert(!referencePpsAllowed());
 // RX and TX service are bounded even when buffers are full or not writable.
 Tunables::receiverProfile=1;referenceBegin();incoming.assign(200,0);writable=0;service(155);assert(rxCount==32&&txCount==0);writable=SERIAL_TX_BUFFER_SIZE-1;service(156);assert(rxCount==32&&txCount<=16);
 // A formatter/EEPROM owner can pump bytes without reentering status output,
 // transmitting, observing the source pin or consuming a reference reset.
 rxCount=txCount=0;
 const int pinsBefore=pinReads, formatsBefore=formatCalls, statusesBefore=statusCalls, startsBefore=starts;
 const bool allowedBefore=referencePpsAllowed();
 referenceDrainRx();
 assert(rxCount==32 && txCount==0 && starts==startsBefore);
 assert(pinReads==pinsBefore && formatCalls==formatsBefore && statusCalls==statusesBefore);
 assert(referencePpsAllowed()==allowedBefore);
 // Complete an M8T configuration through the actual integration, then qualify
 // only when both independent epochs advance. A bad TP immediately blocks it.
 incoming.clear();outgoing.clear();now=1000;pinLevel=HIGH;referenceBegin();referenceConsumeReset();
 Bytes q=request();assert(q[2]==10&&q[3]==4);Bytes ver(70);memcpy(ver.data()+40,"NEO-M8T",7);inject(frame(10,4,ver));
 for(int i=0;i<8;++i) {
  Bytes set=request();assert(set[2]==6);
  if(i==2) { // Read the real UART1 settings before writing protocol enables.
   assert(set[3]==0 && set[4]==1 && set[6]==1);
   Bytes port(20);port[0]=1;put(port,4,0x8d0);put(port,8,9600);port[12]=7;port[14]=1;
   inject(frame(6,0,port));set=request();port[14]=3;
   assert(set.size()==28 && !memcmp(set.data()+6,port.data(),20));
  }
  inject(frame(5,1,{6,set[3]}));
  Bytes poll=request();assert(poll[2]==6&&poll[3]==set[3]);
  if(i>=4) {
   assert(set[3]==1 && poll[4]==2);
   Bytes rates(8);rates[0]=set[6];rates[1]=set[7];rates[3]=set[8];
   inject(frame(6,1,rates));
  } else inject(frame(6,set[3],Bytes(set.begin()+6,set.end()-2)));
 }
 service(now+31);referenceConsumeReset();assert(!referencePpsAllowed());
 assert(referenceFailureMask()==(ReferenceFailure::NavUnseen|ReferenceFailure::TimePulseUnseen));
 nav(20000);pulse(2000);assert(!referencePpsAllowed());
 assert(referenceFailureMask()==(ReferenceFailure::NavProgression|ReferenceFailure::TimePulseProgression));
 nav(21000);pulse(3000);assert(referencePpsAllowed());
 assert(!referenceConsumeReset());pulse(4000,false);assert(!referencePpsAllowed());assert(!referenceConsumeReset());
 nav(22000);pulse(5000);assert(referencePpsAllowed());assert(!referenceConsumeReset());
 // A selected but stale receiver cannot fall back to the qualified external source.
 service(now+2600);assert(!referencePpsAllowed());assert(!referenceConsumeReset());
 // Configure the PMTK profile through the shared wrapper. Qualification is
 // source-specific: valid external PPS cannot stand in for a bad GPS fix.
 incoming.clear();outgoing.clear();now=6000;pinLevel=HIGH;
 Tunables::receiverProfile=5;Tunables::externalPpsQualified=1;referenceBegin();referenceConsumeReset();
 assert(nmeaRequest()==nmea("PMTK605"));
 inject(nmea("PMTK705,AXN_2.10_3339_2012072601,5223,PA6H,1.0"));
 assert(nmeaRequest()==nmea("PMTK314,0,1,0,1,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0"));
 inject(nmea("PMTK001,314,3"));assert(nmeaRequest()==nmea("PMTK414"));
 inject(nmea("PMTK514,0,1,0,1,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0"));
 assert(nmeaRequest()==nmea("PMTK220,1000"));inject(nmea("PMTK001,220,3"));
 service(now+31);referenceConsumeReset();assert(!referencePpsAllowed());
 inject(nmea("GPRMC,120000.00,A,5100.000,N,00000.000,E,0,0,041126,,,A"));assert(!referencePpsAllowed());
 inject(nmea("GPRMC,120001.00,A,5100.000,N,00000.000,E,0,0,041126,,,A"));assert(referencePpsAllowed());
 // Parsing may advance receiver state, but source admission remains the main
 // service's responsibility; no recursive eligibility/status work is allowed.
 { const Bytes bad=nmea("GPRMC,120002.00,V,5100.000,N,00000.000,E,0,0,041126,,,A");
   incoming.insert(incoming.end(),bad.begin(),bad.end());
   const int f=formatCalls, st=statusCalls, pins=pinReads;
   while(!incoming.empty()) { rxCount=txCount=0;referenceDrainRx();assert(rxCount<=32 && txCount==0); }
   assert(referencePpsAllowed() && formatCalls==f && statusCalls==st && pinReads==pins);
   service(++now);assert(!referencePpsAllowed());
   const std::string& loss=events.back();
   assert(key(loss,"fail")=="0010" && key(loss,"rmc")=="86" && key(loss,"parse")=="3");
   assert(key(loss,"step")=="1" && key(loss,"step_known")=="1" && key(loss,"rmc_invalid")=="1");
 }
 inject(nmea("GPRMC,120002.00,V,5100.000,N,00000.000,E,0,0,041126,,,A"));assert(!referencePpsAllowed());assert(!referenceConsumeReset());
 inject(nmea("GPRMC,120002.00,A,5100.000,N,00000.000,E,0,0,041126,,,A"));assert(referencePpsAllowed());
 // A transient RMC rejection while pumping serial is counted even if the
 // next foreground admission decision sees a valid, consecutive epoch.
 const size_t eventsBefore=events.size();
 for(char status:{'V','A'}) {
  const Bytes sentence=nmea(std::string("GPRMC,120003.00,")+status+",5100.000,N,00000.000,E,0,0,041126,,,A");
  incoming.insert(incoming.end(),sentence.begin(),sentence.end());
 }
 while(!incoming.empty())referenceDrainRx();
 emitReferenceStatus();
 assert(key(statuses.back(),"rmc_invalid")=="2"); // Latest applied snapshot.
 service(++now);emitReferenceStatus();
 assert(referencePpsAllowed() && events.size()==eventsBefore);
 assert(key(statuses.back(),"rmc_invalid")=="3");
 service(now+2600);assert(!referencePpsAllowed());assert(!referenceConsumeReset());
 pinLevel=LOW;service(now+1);assert(!referencePpsAllowed());service(now+30);assert(referencePpsAllowed());
 pinLevel=HIGH;service(now+1);assert(!referencePpsAllowed());service(now+30);assert(!referencePpsAllowed());
 // Real driver and foreground adapter. Both capture identifiers wrap.
 captureSeq = UINT32_MAX - 2U;
 captureTick = UINT32_MAX - 24000000U;
 const auto countUtc = [&]() {
   unsigned count=0;
   for (const auto& entry:events) if (entry.find("PPS_UTC,1,")==0) ++count;
   return count;
 };
 const auto paired = [&](const std::string& time, uint32_t lag, bool fresh=true,
                         bool publishCapture=true, bool publishLabel=true) {
   const uint32_t edgeMs = captureMs ? captureMs + 1000U : now + 1000U;
   service(edgeMs);
   captureMs=edgeMs;
   ++captureSeq;
   captureTick+=16000000U;
   if (publishCapture) referenceNotePpsCapture(captureSeq,captureTick,now);
   if (fresh) service(edgeMs + lag - 1U);
   else now=edgeMs + lag - 1U;
   inject(nmea("GPRMC,"+time+",A,5100.000,N,00000.000,E,0,0,041126,,,A"));
   if (publishLabel) referencePublishPpsUtc();
 };
 const unsigned utcBefore = countUtc();
 paired("120004.00", 180); paired("120005.00", 180);
 assert(countUtc()==utcBefore);
 paired("120006.00", 180);
 assert(countUtc()==utcBefore+1 && captureSeq==0U);
 assert(events.back()=="PPS_UTC,1,0,"+std::to_string(captureTick)+",847108806");
 // A late frame, backlog, non-integer epoch or missing raw CPS yields no label.
 paired("120007.00", PPS_UTC_MAX_MS + 20U);
 paired("120008.00", 180, false);
 paired("120009.01", 180);
 paired("120010.00", 180, true, false);
 paired("120011.00", 180); paired("120012.00", 180);
 assert(countUtc()==utcBefore+1);
 paired("120013.00", 180);
 assert(countUtc()==utcBefore+2);
 // Lose a pulse while the RMC stream continues. Contiguous seconds alone are insufficient.
 captureMs += 1000U;
 captureTick += 16000000U;
 paired("120015.00", 180); paired("120016.00", 180);
 assert(countUtc()==utcBefore+2);
 paired("120017.00", 180);
 assert(countUtc()==utcBefore+3);
 // Selecting the external reference suppresses Adafruit labels.
 pinLevel=LOW;service(now+1);service(now+30);
 paired("120018.00", 180); paired("120019.00", 180); paired("120020.00", 180);
 assert(countUtc()==utcBefore+3);
 // The receiver can restart during a USB/EEPROM receive-only pump. A valid
 // pending association then must be dropped even at an unchanged baud.
 pinLevel=HIGH;service(now+1);service(now+30);referenceConsumeReset();
 paired("120021.00", 180);
 paired("120022.00", 180);
 paired("120023.00", 180, true, true, false);
 const Bytes restart = nmea("PMTK010,001");
 incoming.insert(incoming.end(), restart.begin(), restart.end());
 const int beforeRestart = starts;
 referenceDrainRx();
 assert(referenceConsumeReset() && starts==beforeRestart && uartBaud==38400);
 referencePublishPpsUtc();
 assert(countUtc()==utcBefore+3);

 // PPS still reaches the pairing adapter when either GNSS UART wire is
 // absent. With receiver TX disconnected the Nano receives no bytes. With
 // Nano TX disconnected it can receive RMC but cannot complete PMTK setup.
 for (bool receiverTxConnected : {false, true}) {
   incoming.clear();
   outgoing.clear();
   captureMs = 0;
   referenceBegin();
   assert(nmeaRequest()==nmea("PMTK605"));
   const uint32_t firstSeq = captureSeq;
   for (unsigned edge = 0; edge < 4; ++edge) {
     const uint32_t pulseMs = captureMs ? captureMs + 1000U : now + 1000U;
     service(pulseMs);
     captureMs = pulseMs;
     ++captureSeq;
     captureTick += 16000000U;
     referenceNotePpsCapture(captureSeq, captureTick, now);
     if (receiverTxConnected) {
       service(pulseMs + 179U);
       inject(nmea("GPRMC,12003" + std::to_string(edge) +
                   ".00,A,5100.000,N,00000.000,E,0,0,041126,,,A"));
     }
     referencePublishPpsUtc();
     assert(!referencePpsAllowed() && countUtc()==utcBefore+3);
   }
   assert(captureSeq-firstSeq==4U);
 }

 // Every receiver/reference setting triggers a restart; unrelated settings do not.
 TunableConfig old{}, changed{};
 #define CHECK_RESTART(field) do { changed=old; ++changed.field; int before=starts; referenceSettingsChanged(old,changed);assert(starts==before+1); } while(0)
 CHECK_RESTART(receiverProfile);CHECK_RESTART(receiverTimingMode);CHECK_RESTART(externalPpsQualified);
 CHECK_RESTART(surveyMinSeconds);CHECK_RESTART(positionAccuracyCm);CHECK_RESTART(fixedXcm);CHECK_RESTART(fixedYcm);CHECK_RESTART(fixedZcm);
 changed=old;changed.seq++;int before=starts;referenceSettingsChanged(old,changed);assert(starts==before);

 // Lose formatter ownership, then serial capacity, across four real admission
 // transitions. FIFO retains the first three snapshots including their times.
 pinLevel=LOW;now+=200;referenceBegin();
 for(unsigned i=0;i<6;++i)service(now+100);
 assert(referencePpsAllowed());
 events.clear();statuses.clear();formatterAvailable=false;
 const uint32_t t=now+1;
 pinLevel=HIGH;service(t);
 const int firstAttempt=formatCalls;
 pinLevel=LOW;service(t+1);service(t+31);
 pinLevel=HIGH;service(t+32);
 pinLevel=LOW;service(t+33);service(t+63);
 assert(referencePpsAllowed() && formatCalls==firstAttempt && events.empty());
 formatterAvailable=true;eventWriterAvailable=false;service(t+100);
 const int firstSerialAttempt=eventAttempts;
 service(t+199);assert(eventAttempts==firstSerialAttempt && events.empty());
 eventWriterAvailable=true;service(t+200);service(t+201);service(t+202);service(t+203);
 assert(events.size()==3 && statuses.empty());
 // Transitions carry immediate evidence; the compatible summary remains on
 // its five-second cadence instead of duplicating each transition burst.
 service(t+5203);
 assert(statuses.size()==1);
 assert(key(events[0],"ms")==std::to_string(t) && key(events[0],"prev")=="0000" && key(events[0],"fail")=="0001");
 assert(key(events[1],"ms")==std::to_string(t+31) && key(events[1],"fail")=="0000");
 assert(key(events[2],"ms")==std::to_string(t+32) && key(events[2],"fail")=="0001");
 assert(key(events[2],"lost")=="1" && key(statuses[0],"lost")=="1");
 assert(key(statuses[0],"v")=="1" && key(statuses[0],"ref_fail")=="0000");
 assert(key(statuses[0],"ms")==std::to_string(t+5203));
 assert(std::stoul(key(statuses[0],"seq"))==std::stoul(key(events[2],"seq"))+1);

 // Shared adapter waits for the actual UART software ring and shift register
 // after sending PMTK251. It then waits for settling before re-identifying.
 incoming.clear();outgoing.clear();
 now+=1;referenceBegin();assert(uartBaud==38400);
 const uint32_t discoveryStart = now;
 assert(nmeaRequest()==nmea("PMTK605"));
 service(discoveryStart+1200);assert(nmeaRequest()==nmea("PMTK605"));
 service(discoveryStart+2400);
 assert(uartBaud==9600 && nmeaRequest()==nmea("PMTK605"));
 USART1.STATUS=0;
 inject(nmea("PMTK705,AXN_2.10_3339_2012072601,5223,PA6H,1.0"));
 assert(nmeaRequest()==nmea("PMTK251,38400"));
 service(now+1);assert(uartBaud==9600);
 USART1.STATUS=USART_TXCIF_bm;
 writable=SERIAL_TX_BUFFER_SIZE-2;
 service(now+1);assert(uartBaud==9600);
 writable=SERIAL_TX_BUFFER_SIZE-1;
 service(now+1);assert(uartBaud==38400 && outgoing.empty());
 service(now+99);assert(outgoing.empty());
 service(now+1);assert(nmeaRequest()==nmea("PMTK605"));
#endif
}
