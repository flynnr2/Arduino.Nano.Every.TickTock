#include "AdafruitGps.h"
#include <cassert>
#include <string>
using S=std::string;
static S line(S x) {unsigned v=0;for(char c:x)v^=c;const char* h="0123456789ABCDEF";return "$"+x+"*"+h[(v>>4)&15]+h[v&15]+"\r\n";}
static void feed(AdafruitGps& a,const S& s,uint32_t now) {for(char c:s)a.ingest(c,now);}
static S take(AdafruitGps& a) {S s;uint8_t b;while(a.takeTxByte(b))s+=char(b);return s;}
static GnssSettings cfg() {return {5,0,60,100,0,0,0};}
static void begin(AdafruitGps& a,uint32_t now=0) {a.begin(cfg(),now);assert(take(a)==line("PMTK605"));}
static const S schedule = ENABLE_GNSS_DIAGNOSTICS ? ",0,1,0,0,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0" :
                                                ",0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0";
static const S readback19="PMTK514"+schedule;
static const S readback22=readback19+",0,0,0";
static void enterOutputSet(AdafruitGps& a) {
 begin(a);feed(a,line("PMTK705,AXN_2.10_3339_2012072601,5223,PA6H,1.0"),1);
 assert(take(a)==line("PMTK314"+schedule));
}
static void enterReadback(AdafruitGps& a) {
 enterOutputSet(a);feed(a,line("PMTK001,314,3"),2);assert(take(a)==line("PMTK414"));
 assert(a.state()==AdafruitGps::State::Readback);
}
static void enterUpdateSet(AdafruitGps& a,const S& response=readback19) {
 enterReadback(a);feed(a,line(response),3);assert(take(a)==line("PMTK220,1000"));
 assert(a.state()==AdafruitGps::State::Set);
}
static void setup(AdafruitGps& a,const S& response=readback19,const S& ack="PMTK001,220,3") {
 enterUpdateSet(a,response);feed(a,line(ack),4);assert(a.state()==AdafruitGps::State::Ready);
}
static void rejectAck(const S& command,const S& tail,const S& response=readback19) {
 AdafruitGps a;
 if(command=="220")enterUpdateSet(a,response);else enterOutputSet(a);
 feed(a,line("PMTK001,"+command+","+tail),4);
 assert(a.state()==AdafruitGps::State::Failed && a.error()==AdafruitGps::Error::Nak);
 assert(take(a).empty() && !a.qualified(4) && a.badFrames()==0);
}
static AdafruitGps::RmcFrame rmc(AdafruitGps& a,uint32_t now,const S& time,const S& date,
                                    char status='A',bool matched=true) {
 feed(a,line("GPRMC,"+time+","+status+",5100.000,N,00000.000,E,0.0,0.0,"+date+",,,A"),now);
 AdafruitGps::RmcFrame observation{};
 assert(a.takeRmcFrame(observation));
 ReferenceObservations progress;
 a.readObservations(now,progress);
 if (matched && observation.wholeActive() && !(progress.flags&ReferenceObservations::StepNegative) &&
     (!(progress.flags&ReferenceObservations::StepKnown) || progress.stepMagnitude))
   a.acceptRmc(observation.second,now,progress.stepMagnitude==1);
 return observation;
}

static void checkRxEvidence() {
 using namespace RmcRxEvidence;
 // A gap alone differs from a received duplicate followed by the same gap.
 for (bool duplicate : {false, true}) {
  AdafruitGps a;setup(a);
  rmc(a,100,"120018","111226");rmc(a,1100,"120019","111226");
  assert(a.rxEvidence()==0 && a.qualified(1100));
  if(duplicate) {
   rmc(a,2100,"120019","111226");
   assert(a.rxEvidence()==Duplicate && a.qualified(2100));
  }
  rmc(a,3100,"120021","111226");
  assert(a.rxEvidence()==(AcceptedTimeGap | (duplicate?Duplicate:0)));
  assert(!a.qualified(3100) && a.badFrames()==0 && a.invalidRmc()==0);
  rmc(a,4100,"120022","111226");
  assert(a.qualified(4100) && (a.rxEvidence() & AcceptedTimeGap));
  a.clearRxEvidence();assert(a.rxEvidence()==0);
 }
 {
  AdafruitGps a;setup(a);rmc(a,100,"120019","111226");
  rmc(a,1100,"120018","111226");assert(a.rxEvidence()==Backward);
  a.clearRxEvidence();rmc(a,2100,"120020","111226",'V');
  assert(a.rxEvidence()==RejectedRmc && a.invalidRmc()==1);
  a.clearRxEvidence();feed(a,line("GPRMC,"),2200);
  assert(a.rxEvidence()==RejectedRmc && a.invalidRmc()==2);
  a.clearRxEvidence();feed(a,"$GPRMC,120020*00\r\n",2300);
  assert(a.rxEvidence()==RejectedFrame && a.badFrames()==1);
 }
 for (bool timeout : {false,true}) {
  AdafruitGps a;setup(a);rmc(a,100,"120019","111226");
  feed(a,"$GPRMC,120020",1100);
  if(timeout)a.service(1351,true);
  rmc(a,2100,"120021","111226");
  assert(a.rxEvidence()==(IncompleteFrame|AcceptedTimeGap));
  assert(a.badFrames()==0 && a.invalidRmc()==0);
 }
 {
  AdafruitGps a;setup(a);rmc(a,100,"120019","111226");
  S unframed=line("GPRMC,120020,A,5100,N,00000,E,0,0,111226,,,A");
  feed(a,unframed.substr(1),1100);rmc(a,2100,"120021","111226");
  assert(a.rxEvidence()==(UnframedBytes|AcceptedTimeGap));
  assert(a.badFrames()==0 && a.invalidRmc()==0);
  begin(a);assert(a.rxEvidence()==0);
 }
}

static void checkCalendarBounds() {
 AdafruitGps a;
 setup(a);
 const struct { const char* time; const char* date; uint32_t seconds; } calendar[] = {
  {"000000", "010100", 0},
  {"235959", "280200", 5097599UL},
  {"000000", "290200", 5097600UL},
  {"000000", "010300", 5184000UL},
  {"000000", "010301", 36720000UL},
  {"235959", "311299", 3155759999UL},
 };
 uint32_t now = 100;
 uint32_t previous = 0;
 for (const auto& sample : calendar) {
  const auto frame=rmc(a, now, sample.time, sample.date);
  ReferenceObservations out;
  a.readObservations(now, out);
  if (now == 100) {
   assert(out.rmcParse == RmcParseOutcome::FirstAccepted);
  } else {
   assert(out.stepMagnitude == sample.seconds - previous);
   assert(a.qualified(now) == (out.stepMagnitude == 1));
  }
  assert(frame.wholeActive() && frame.second==sample.seconds);
  previous = sample.seconds;
  now += 1000;
 }

 const struct { const char* time; const char* date; } invalid[] = {
  {"", "010100"}, {"00000", "010100"}, {"000000.", "010100"},
  {"000000.0x", "010100"}, {"000000", ""}, {"000000", "01010"},
  {"000000", "0101000"}, {"000000", "290201"}, {"000000", "310400"},
  {"000000", "011300"},
 };
 for (const auto& sample : invalid) {
  const auto frame=rmc(a, now, sample.time, sample.date);
  ReferenceObservations out;
  a.readObservations(now, out);
  assert(out.rmcParse == RmcParseOutcome::InvalidEpoch && !a.qualified(now));
  assert(!frame.timestampKnown() && !frame.wholeActive());
  now += 1000;
 }
 assert(a.invalidRmc() == sizeof(invalid) / sizeof(invalid[0]) && a.badFrames() == 0);

 setup(a);
 using Parse=RmcParseOutcome;
 const auto first=rmc(a,100,"000000.00","010100",'A',false);
 assert(first.wholeActive() && first.second==0);
 assert(a.failureMask(100)==ReferenceFailure::NavUnseen);
 a.acceptRmc(first.second,100,false);
 assert(rmc(a,200,"000000.00000000","010100").parse==Parse::Duplicate);
 assert(rmc(a,300,"000000.100","010100").parse==Parse::SameSecondDifferentFraction);
 const auto exact=rmc(a,400,"000000.1","010100");
 assert(exact.parse==Parse::Duplicate && exact.fraction==100000 && !exact.wholeActive());
 const auto different=rmc(a,500,"000000.900","010100");
 assert(different.parse==Parse::SameSecondDifferentFraction && different.fraction==900000);
 assert(rmc(a,600,"000000.00000001","010100").parse==Parse::InvalidEpoch);
 assert(rmc(a,700,"000001.01","010100").parse==Parse::FractionalTimestamp);
 assert(!a.qualified(700));
 const auto future=rmc(a,800,"235959","311299",'A',false);
 assert(future.parse==Parse::ForwardGap);
 const auto next=rmc(a,1100,"000001.000000","010100");
 assert(next.wholeActive() && next.second==1 && a.qualified(1100));
}

int main() {
 checkRxEvidence();
 checkCalendarBounds();
 {AdafruitGps a;
  assert(a.state()==AdafruitGps::State::Disabled && a.error()==AdafruitGps::Error::NoProfile);
  auto disabled=cfg();disabled.profile=0;a.begin(disabled,0);
  assert(a.state()==AdafruitGps::State::Disabled && a.error()==AdafruitGps::Error::NoProfile);
  auto invalid=cfg();invalid.profile=GNSS_TARGET_NEO_M8T;a.begin(invalid,0);
  assert(a.state()==AdafruitGps::State::Failed && a.error()==AdafruitGps::Error::InvalidSettings);
  setup(a);assert(a.error()==AdafruitGps::Error::None);
  a.begin(invalid,100);assert(a.error()==AdafruitGps::Error::InvalidSettings);
  setup(a);assert(a.error()==AdafruitGps::Error::None);
 }
 {AdafruitGps a;
  const auto check=[&](uint32_t now,uint16_t mask,RmcParseOutcome parse,char status,
                       uint8_t flags,uint32_t age,uint32_t step) {
   ReferenceObservations out;
   a.readObservations(now,out);
   assert(a.failureMask(now)==mask && a.qualified(now)==(mask==0));
   assert(out.rmcParse==parse && out.rmcStatus==status && out.flags==flags);
   assert(out.navAge==age && out.stepMagnitude==step);
  };
  using namespace ReferenceFailure;
  const uint8_t nav=ReferenceObservations::NavKnown, step=ReferenceObservations::StepKnown;
  const uint8_t negative=ReferenceObservations::StepNegative;
  check(0,ReceiverNotReady,RmcParseOutcome::None,0,0,0,0);
  setup(a);check(5,NavUnseen,RmcParseOutcome::None,0,0,0,0);
  rmc(a,100,"235959","311226");check(100,NavProgression,RmcParseOutcome::FirstAccepted,'A',nav,0,0);
  rmc(a,1100,"000000","010127");check(3600,0,RmcParseOutcome::Consecutive,'A',nav|step,2500,1);
  check(3601,NavStale,RmcParseOutcome::Consecutive,'A',nav|step,2501,1);
  rmc(a,3602,"000000","010127");check(3602,NavStale,RmcParseOutcome::Duplicate,'A',nav|step,2502,0);
  rmc(a,3603,"235959","311226");check(3603,NavStale,RmcParseOutcome::Backward,'A',nav|step|negative,2503,1);
  rmc(a,3700,"000003","010127");check(3700,NavProgression,RmcParseOutcome::ForwardGap,'A',nav|step,0,3);
  rmc(a,3800,"000004","010127",'V');
  check(3800,NavInvalid|NavProgression,RmcParseOutcome::InactiveStatus,'V',nav|step,100,1);
  rmc(a,3900,"000004","300227");
  check(3900,NavInvalid|NavProgression,RmcParseOutcome::InvalidEpoch,'A',nav,200,0);
  feed(a,line("GPRMC,000004,A"),4000);
  check(4000,NavInvalid|NavProgression,RmcParseOutcome::MalformedFields,'A',nav,300,0);
  rmc(a,4100,"000004","010127");check(4100,0,RmcParseOutcome::Duplicate,'A',nav|step,0,1);
  S corrupt=line("GPRMC,000005,A,5100.000,N,00000.000,E,0,0,010127,,,A");
  corrupt[corrupt.size()-4]='Z';feed(a,corrupt,4200);
  check(4200,0,RmcParseOutcome::MalformedFrame,0,nav,100,0);
  assert(a.invalidRmc()==3 && a.badFrames()==1);
  setup(a);check(5,NavUnseen,RmcParseOutcome::None,0,0,0,0);
  assert(a.invalidRmc()==0);
  rmc(a,0xffffff00,"000000","311299");rmc(a,0xffffff20,"000001","311299");
  check(0x100,0,RmcParseOutcome::Consecutive,'A',nav|step,480,1);
  rmc(a,0x200,"000000","010100");
  check(0x200,0,RmcParseOutcome::Backward,'A',nav|step|negative,736,3155673601UL);
 }
 {AdafruitGps a;setup(a);assert(!a.qualified(5));rmc(a,100,"235959.00","311226");assert(!a.qualified(100));rmc(a,1100,"000000.00","010127");assert(a.qualified(1100));assert(!a.qualified(3601));rmc(a,3700,"000000.00","010127");assert(!a.qualified(3700));rmc(a,3800,"235959.00","311226");assert(!a.qualified(3800));rmc(a,3900,"000001.00","010127");assert(a.qualified(3900));rmc(a,4000,"000002.00","010127",'V');assert(!a.qualified(4000));rmc(a,4100,"000002.00","010127");assert(a.qualified(4100));rmc(a,4200,"000004.00","010127");assert(!a.qualified(4200));rmc(a,4300,"000005.00","010127");assert(a.qualified(4300));}
 {AdafruitGps a;setup(a);rmc(a,1,"235959","280224");rmc(a,2,"000000","290224");assert(a.qualified(2));rmc(a,3,"000001","290223");assert(!a.qualified(3));rmc(a,4,"246001","290224");assert(!a.qualified(4));}
 // A timeout first retries the same rate, then advances to the factory rate.
 {AdafruitGps a;begin(a,0xfffffff0);
  a.service(0x000004a0,true);assert(a.baud()==38400 && take(a)==line("PMTK605"));
  a.service(0x00000950,true);assert(a.baud()==9600 && take(a)==line("PMTK605"));}
 {AdafruitGps a;setup(a);rmc(a,0xffffff00,"120000","010126");rmc(a,0xffffff20,"120001","010126");assert(a.qualified(0x100));assert(!a.qualified(0x1000));}
 for(const S& response:{S("PMTK705,"),S("PMTK705,AX"),S("PMTK705,AXN_"),S("PMTK705,AXN_1,"),S("PMTK705,foo,bar")}) {
  AdafruitGps a;begin(a);feed(a,line(response),1);assert(a.error()==AdafruitGps::Error::Identity);
 }
 {AdafruitGps a;begin(a);feed(a,line("PMTK705,AXN_2.10,5223,PA6H,1.0"),1);take(a);feed(a,line("PMTK001,314,2"),2);assert(a.error()==AdafruitGps::Error::Nak);}
 {AdafruitGps a;begin(a);feed(a,line("PMTK705,AXN_2.10,5223,PA6H,1.0"),1);take(a);feed(a,line("PMTK001,314,3"),2);take(a);feed(a,line("PMTK514,1,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0"),3);assert(a.error()==AdafruitGps::Error::Readback);}
 {AdafruitGps a;begin(a);S corrupt=line("PMTK705,AXN_2.10,5223,PA6H,1.0");corrupt[4]^=1;feed(a,corrupt,1);assert(a.badFrames()==1);feed(a,"$"+S(200,'X')+"\n",2);assert(a.badFrames()==2);feed(a,"$PMTK705,AX",3);a.service(300,true);feed(a,"N_2.10,5223,PA6H,1.0*00\r\n",301);assert(a.state()==AdafruitGps::State::Identify);}
 {AdafruitGps a;auto s=cfg();s.timingMode=1;a.begin(s,0);assert(a.error()==AdafruitGps::Error::InvalidSettings);}
 // Pi diagnostic sentences must coexist with the Nano's unchanged RMC gate.
 {AdafruitGps a;setup(a);rmc(a,100,"120000","010126");rmc(a,1100,"120001","010126");
  assert(a.qualified(1100));
  feed(a,line("GPGGA,120001,5100.000,N,00000.000,E,1,08,0.9,100.0,M,0.0,M,,"),1200);
  feed(a,line("GPGSA,A,3,01,02,03,04,05,06,07,08,,,,,1.2,0.9,1.0"),1300);
  feed(a,line("GPGSV,2,1,08,01,45,100,40,02,50,120,42,03,30,200,35,04,60,250,45"),1400);
  feed(a,line("GPGSV,2,2,08,05,45,100,40,06,50,120,42,07,30,200,35,08,60,250,45"),1500);
  assert(a.badFrames()==0 && a.qualified(1500));
  feed(a,line("GPGGA,120004,5100.000,N,00000.000,E,1,08,0.9,100.0,M,0.0,M,,"),3700);
  assert(!a.qualified(3700)); // GGA/GSA/GSV never refresh RMC time eligibility.
 }
 // The observed receiver echoes the 1000 ms interval in its successful PMTK220 ACK.
 // Both ACK forms must work with both supported readback layouts and preserve RMC qualification.
 for(const S& response:{readback19,readback22}) {
  for(const S& ack:{S("PMTK001,220,3"),S("PMTK001,220,3,1000")}) {
   AdafruitGps a;setup(a,response,ack);assert(a.error()==AdafruitGps::Error::None);
   assert(!a.qualified(5));rmc(a,100,"120000","010126");assert(!a.qualified(100));
   rmc(a,1100,"120001","010126");assert(a.qualified(1100));
   assert(a.badFrames()==0);
  }
  // Only the exact requested interval may be echoed, with no extra or empty fields.
  for(const S& tail:{S("3,999"),S("3,1001"),S("3,0"),S("3,01000"),
      S("3,"),S("3,1000,"),S("3,1000,0")})rejectAck("220",tail,response);
 }
 // The PMTK220 echo exception must not weaken PMTK314 ACK validation.
 for(const S& tail:{S("3,1000"),S("3,0"),S("3,"),S("3,1000,0")})rejectAck("314",tail);
 for(const S& command:{S("314"),S("220")}) {
  for(const S& flag:{S("0"),S("1"),S("2"),S("4"),S("9"),S("-1"),S("03"),S(""),S("x")}) {
   rejectAck(command,flag);rejectAck(command,flag+",1000");
  }
 }
 // Check every rate, including disabled sentences and all three extension fields.
 for(const S& layout:{readback19,readback22}) {
  const unsigned fields=layout==readback19?19U:22U;
  for(unsigned field=0;field<fields;++field) {
   AdafruitGps a;enterReadback(a);S response=layout;
   response[8+2*field]=response[8+2*field]=='0'?'1':'0';
   feed(a,line(response),3);
   assert(a.state()==AdafruitGps::State::Failed);
   assert(a.error()==AdafruitGps::Error::Readback);
   assert(take(a).empty() && !a.qualified(3) && a.badFrames()==0);
  }
 }
 // Other field counts and malformed tokens must not be accepted as compatible tails.
 for(const S& response:{readback19+",0",readback19+",0,0",readback22+",0",
     readback22+",0,0",readback19+",",readback22+",",
     readback19.substr(0,readback19.size()-2),
     readback22.substr(0,readback22.size()-2),
     S("PMTK514,,")+readback19.substr(10),
     readback19.substr(0,readback19.size()-1),
     readback22.substr(0,readback22.size()-1),
     S("PMTK514,00")+readback19.substr(9),
     S("PMTK514,10")+readback19.substr(9),
     S("PMTK514,0,01")+readback19.substr(11),
     S("PMTK514,x")+readback19.substr(9),
     readback22.substr(0,readback22.size()-1)+"00",
     readback22.substr(0,readback22.size()-1)+"x"}) {
  AdafruitGps a;enterReadback(a);feed(a,line(response),3);
  assert(a.state()==AdafruitGps::State::Failed);
  assert(a.error()==AdafruitGps::Error::Readback);
  assert(take(a).empty() && !a.qualified(3) && a.badFrames()==0);
 }
 // Bad checksums must never advance readback; a subsequent valid reply can recover.
 for(const S& response:{readback19,readback22}) {
  AdafruitGps a;enterReadback(a);S corrupt=line(response);
  corrupt[corrupt.size()-4]=corrupt[corrupt.size()-4]=='0'?'1':'0';
  feed(a,corrupt,3);assert(a.badFrames()==1);
  corrupt=line(response);corrupt[corrupt.size()-4]='Z';feed(a,corrupt,4);
  assert(a.badFrames()==2 && a.state()==AdafruitGps::State::Readback);
  assert(a.error()==AdafruitGps::Error::None && take(a).empty() && !a.qualified(4));
  feed(a,line(response),5);assert(take(a)==line("PMTK220,1000"));
  feed(a,line("PMTK001,220,3"),6);assert(a.state()==AdafruitGps::State::Ready);
 }

}
