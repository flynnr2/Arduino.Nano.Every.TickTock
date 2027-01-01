#include "GnssController.h"
#include <cassert>
#include <cstdint>
#include <cstring>
#include <vector>
using V=std::vector<uint8_t>;
static void put(V& p, int at, uint32_t v) { for(int i=0;i<4;i++) p[at+i]=v>>(8*i); }
static V packet(uint8_t c,uint8_t id,V p={}) {
 V v={0xb5,0x62,c,id,uint8_t(p.size()),uint8_t(p.size()>>8)}; v.insert(v.end(),p.begin(),p.end());
 uint8_t a=0,b=0; for(size_t i=2;i<v.size();i++){a+=v[i];b+=a;}v.push_back(a);v.push_back(b);return v;
}
static void feed(GnssController& c,const V& p,uint32_t now) {for(auto b:p)c.ingest(b,now);}
static V take(GnssController& c) {V v;uint8_t b;while(c.takeTxByte(b))v.push_back(b);return v;}
static GnssSettings settings(int profile,int mode=0) {return {uint8_t(profile),uint8_t(mode),60,100,123,456,789};}
static void identify(GnssController& controller, const GnssSettings& config, uint32_t now=0) {
  controller.begin(config, now);
  assert(take(controller) == packet(10, 4));
  V identity(70);
  const char* names[] = {"", "NEO-M8T", "NEO-F10T", "MAX-M10S", "ZED-F9T", "", "MOD=MAX-M8Q-0"};
  const char* model = names[config.profile];
  std::memcpy(identity.data() + 40, model, std::strlen(model));
  feed(controller, packet(10, 4, identity), now);
  assert(controller.state() == GnssController::State::Set);
}

static void identify(GnssController& controller, int profile, uint32_t now=0) {
  identify(controller, settings(profile), now);
}

static void feedNmeaBurst(GnssController& controller, uint32_t now) {
  // Exercise a shared receiver UART with long multi-constellation GSV traffic.
  V nmea(500, 'A');
  nmea[0] = '$';
  nmea[1] = 'G';
  nmea.back() = '\n';
  feed(controller, nmea, now);
}

static void exchangeLegacy(GnssController& controller, uint8_t id, const V& requested,
                           const V& poll, const V& reply, uint32_t now) {
  assert(take(controller) == packet(6, id, requested));
  feedNmeaBurst(controller, now);
  feed(controller, packet(5, 1, {6, id}), now);
  assert(take(controller) == packet(6, id, poll));
  feed(controller, packet(6, id, reply), now);
}

static void configureLegacy(GnssController& controller, const GnssSettings& config,
                            uint8_t pulseVersion = 1) {
  V pulse(32);
  pulse[1] = pulseVersion;
  put(pulse, 8, 1000000);
  put(pulse, 12, 1000000);
  put(pulse, 16, 100000);
  put(pulse, 20, 100000);
  put(pulse, 28, 0x77);
  V readback = pulse;
  if (config.profile == GNSS_TARGET_MAX_M8Q) readback[6] = 23; // read-only RF delay
  exchangeLegacy(controller, 0x31, pulse, {}, readback, 1);

  if (config.profile == GNSS_TARGET_NEO_M8T) {
    V timing(28);
    timing[0] = config.timingMode;
    put(timing, 4, uint32_t(config.xCm));
    put(timing, 8, uint32_t(config.yCm));
    put(timing, 12, uint32_t(config.zCm));
    put(timing, 16, config.accuracyCm * 10U);
    put(timing, 20, config.surveySeconds);
    put(timing, 24, config.accuracyCm * 10U);
    exchangeLegacy(controller, 0x3d, timing, {}, timing, 2);
  }

  assert(take(controller) == packet(6, 0, {1}));
  V port(20);
  port[0] = 1;
  port[2] = 0x24;
  put(port, 4, 0x08d0);
  put(port, 8, controller.baud());
  port[12] = 7;
  port[14] = 1;
  port[16] = 2;
  feed(controller, packet(6, 0, port), 3);
  port[14] = 3;
  exchangeLegacy(controller, 0, port, {1}, port, 3);

  const V rate{0xe8, 3, 1, 0, 0, 0};
  exchangeLegacy(controller, 8, rate, {}, rate, 4);
  const uint8_t ids[] = {4, 0, 2, 3, 1, 5}; // RMC, GGA, GSA, GSV, GLL, VTG
  for (uint8_t index = 0; index < sizeof(ids); ++index) {
    const uint8_t message = ids[index];
    const uint8_t cadence = message == 4 ? 1 : message == 2 ? ENABLE_GNSS_DIAGNOSTICS :
                            message == 3 ? 5 * ENABLE_GNSS_DIAGNOSTICS : 0;
    exchangeLegacy(controller, 1, {0xf0, message, cadence}, {0xf0, message},
                   {0xf0, message, 9, cadence, 7, 0, 0, 0}, 5 + index);
  }
  assert(controller.state() == GnssController::State::Ready);
  assert(!controller.hasTx());
}

enum class ReadbackFault { None, Value, Width, Key, Layer, Version, Position };

static void configureModern(GnssController& controller, const GnssSettings& config,
                            size_t badIndex=0, ReadbackFault fault=ReadbackFault::None) {
  struct Field { uint32_t key, value; uint8_t width; };
  // Independent wire expectations include explicit widths, so they catch
  // regressions in both lookup and size-code decoding.
  const Field fields[] = {
    {0x10740001, 1, 1}, {0x10740002, 1, 1}, // UART1 UBX and NMEA
    {0x30210001, 1000, 2}, {0x30210002, 1, 2}, // 1 Hz, once per solution
    {0x209100ac, 1, 1}, {0x209100bb, 0, 1}, {0x209100c0, ENABLE_GNSS_DIAGNOSTICS, 1}, {0x209100c5, 5 * ENABLE_GNSS_DIAGNOSTICS, 1},
    {0x20050023, 0, 1}, {0x20050030, 1, 1},
    {0x40050002, 1000000, 4}, {0x40050003, 1000000, 4},
    {0x40050004, 100000, 4}, {0x40050005, 100000, 4},
    {0x10050007, 1, 1}, {0x10050008, 1, 1}, {0x10050009, 1, 1},
    {0x1005000a, 1, 1}, {0x1005000b, 1, 1}, {0x2005000c, 0, 1},
    {0x209100ca, 0, 1}, {0x209100b1, 0, 1}, // GLL and VTG disabled
    {0x20030001, 0, 1}, {0x20030002, 0, 1}, // Disable time mode and select ECEF.
    {0x40030003, uint32_t(config.xCm), 4},
    {0x40030004, uint32_t(config.yCm), 4},
    {0x40030005, uint32_t(config.zCm), 4},
    {0x20030006, 0, 1}, {0x20030007, 0, 1}, {0x20030008, 0, 1},
    {0x4003000f, config.accuracyCm * 100U, 4},
    {0x40030010, config.surveySeconds, 4},
    {0x40030011, config.accuracyCm * 100U, 4},
    {0x20030001, config.timingMode, 1}, // Enable time mode after position readback.
  };
  const size_t count = config.profile == 3 ? 22 : sizeof(fields) / sizeof(fields[0]);
  assert(fault == ReadbackFault::None || badIndex < count);

  for (size_t index = 0; index < count; ++index) {
    assert(controller.state() == GnssController::State::Set);
    const auto& field = fields[index];
    V set{0, 1, 0, 0}; // Version 0, RAM-layer mask only, no transaction.
    set.resize(8 + field.width);
    put(set, 4, field.key);
    for (uint8_t byte = 0; byte < field.width; ++byte) {
      set[8 + byte] = uint8_t(field.value >> (8 * byte));
    }
    assert(take(controller) == packet(6, 0x8a, set));
    feedNmeaBurst(controller, index);
    feed(controller, packet(5, 1, {6, 0x8a}), index);

    V get(8);
    put(get, 4, field.key); // Version 0, selected layer RAM, position 0.
    assert(controller.state() == GnssController::State::Readback);
    assert(take(controller) == packet(6, 0x8b, get));
    V reply = set;
    reply[0] = 1;
    reply[1] = 0;
    if (fault != ReadbackFault::None && index == badIndex) {
      switch (fault) {
        case ReadbackFault::Value: reply.back() ^= 1; break;
        case ReadbackFault::Width: reply.pop_back(); break;
        case ReadbackFault::Key: reply[4] ^= 1; break;
        case ReadbackFault::Layer: reply[1] = 1; break;
        case ReadbackFault::Version: reply[0] = 0; break;
        case ReadbackFault::Position: reply[2] = 1; break;
        case ReadbackFault::None: break;
      }
      feed(controller, packet(6, 0x8b, reply), index);
      assert(controller.state() == GnssController::State::Failed);
      assert(controller.error() == GnssController::Error::Readback);
      assert(!controller.hasTx());
      return;
    }
    feed(controller, packet(6, 0x8b, reply), index);
  }
  // The first absent key cleanly ends configuration, including M10S's
  // earlier end at the unsupported timing-mode section.
  assert(controller.state() == GnssController::State::Ready);
  assert(!controller.hasTx());
}

static void configure(GnssController& controller, const GnssSettings& config) {
  if (config.profile == 1 || config.profile == 6) configureLegacy(controller, config);
  else configureModern(controller, config);
}

static void checkMonitor(GnssController& controller, const GnssSettings& config) {
  const V polls[] = {packet(1, 7), packet(13, 1),
                     config.profile == 4 ? packet(1, 0x3b) : packet(13, 4)};
  const unsigned count = config.timingMode == 1 ? 3 : 2;
  uint32_t now = 100;
  for (unsigned cycle = 0; cycle < 2; ++cycle) {
    for (unsigned index = 0; index < count; ++index) {
      controller.service(now);
      assert(take(controller) == polls[index]);
      controller.service(now + 299);
      assert(!controller.hasTx());
      now += 300;
    }
  }
}

static void checkConfigurationVariants() {
  for (int profile : {1, 2, 3, 4, 6}) {
    for (int mode = 0; mode <= (profile == 3 || profile == 6 ? 0 : 2); ++mode) {
      for (bool upper : {false, true}) {
        auto config = settings(profile, mode);
        config.surveySeconds = upper ? 86400 : 1;
        config.accuracyCm = upper ? 1000000 : 1;
        const int32_t sign = upper ? 1 : -1;
        config.xCm = sign * 700000000L;
        config.yCm = -sign * 700000000L;
        config.zCm = sign;
        GnssController controller;
        identify(controller, config);
        configure(controller, config);
        checkMonitor(controller, config);
      }
    }
  }

  for (int profile : {2, 3, 4}) {
    for (size_t index = 0; index < (profile == 3 ? 22U : 34U); ++index) {
      GnssController controller;
      const auto config = settings(profile);
      identify(controller, config);
      configureModern(controller, config, index, ReadbackFault::Value);
    }
  }
  for (ReadbackFault fault : {ReadbackFault::Width, ReadbackFault::Key, ReadbackFault::Layer,
                              ReadbackFault::Version, ReadbackFault::Position}) {
    GnssController controller;
    const auto config = settings(4, 2);
    identify(controller, config);
    configureModern(controller, config, 22, fault); // First four-byte ECEF value.
  }
}

static void legacy_to_port(GnssController& c) {
 identify(c,1);
 for(int i=0;i<2;++i) {V set=take(c);feed(c,packet(5,1,{6,set[3]}),i);take(c);feed(c,packet(6,set[3],V(set.begin()+6,set.end()-2)),i);}
 V poll=take(c);assert(poll[3]==0&&poll[4]==1&&poll[6]==1);
}
static V legacy_port(GnssController& c) {V p(20);p[0]=1;put(p,4,0x8d0);put(p,8,c.baud());p[12]=7;p[14]=1;return p;}
static void pvt(GnssController& c,uint32_t t,uint32_t tow,bool good=true) {V p(92);put(p,0,tow);p[11]=7;p[20]=3;p[21]=good;put(p,12,100);feed(c,packet(1,7,p),t);}
static void tp(GnssController& c,uint32_t t,uint32_t tow,bool good=true) {V p(16);put(p,0,tow);p[14]=good?3:0x23;feed(c,packet(13,1,p),t);}
static void svin(GnssController& c,int profile,uint32_t t,uint32_t tow,uint32_t acc,bool good=true) {
 if(profile==4){V p(40);put(p,4,tow);put(p,8,60);put(p,28,acc);p[36]=good;feed(c,packet(1,0x3b,p),t);}
 else {V p(28);put(p,0,60);put(p,16,acc);p[24]=good;feed(c,packet(13,4,p),t);}
}
static void checkM8QIdentity() {
  const auto config = settings(GNSS_TARGET_MAX_M8Q);
  GnssController controller;
  auto identifyRom = [&](const char* software, const char* protocol, const char* module) {
    V version(100);
    std::memcpy(version.data(), software, std::strlen(software));
    std::memcpy(version.data() + 30, "00080000", 8);
    std::memcpy(version.data() + 40, protocol, std::strlen(protocol));
    std::memcpy(version.data() + 70, module, std::strlen(module));
    controller.begin(config, 0);
    assert(controller.baud() == 9600);
    assert(take(controller) == packet(10, 4));
    feed(controller, packet(10, 4, version), 0);
  };
  const char* rom3 = "ROM CORE 3.01 (107888)";
  identifyRom("2.01 (75331)", "PROTVER 15.00", "GPS;SBAS;GLO;BDS;QZSS");
  configureLegacy(controller, config, 0);
  identifyRom(rom3, "PROTVER=18.00", "FWVER=SPG 3.01");
  configureLegacy(controller, config);
  checkMonitor(controller, config);
  for (auto field : {"MOD=MAX-M8C-0", "MOD NEO-M8T", "MOD=MAX-M8QX"}) {
    identifyRom(rom3, "PROTVER=18.00", field);
    assert(controller.error() == GnssController::Error::Identity && !controller.hasTx());
  }
  identifyRom(rom3, "PROTVER=20.00", "");
  assert(controller.error() == GnssController::Error::Identity && !controller.hasTx());
  identifyRom("EXT CORE 3.01 (107900)", "PROTVER=18.00", "");
  assert(controller.error() == GnssController::Error::Identity && !controller.hasTx());

  identifyRom(rom3, "PROTVER=18.00", "MOD=MAX-M8Q-0");
  V pulse = take(controller);
  feed(controller, packet(5, 1, {6, 0x31}), 1);
  assert(take(controller) == packet(6, 0x31));
  pulse[6 + 28] ^= 0x40; // a different PPS polarity must fail readback
  feed(controller, packet(6, 0x31, V(pulse.begin()+6, pulse.end()-2)), 2);
  assert(controller.error() == GnssController::Error::Readback && !controller.hasTx());
}

int main() {
#if GNSS_TARGET == GNSS_TARGET_ALL || GNSS_TARGET == GNSS_TARGET_MAX_M8Q
 checkM8QIdentity();
#endif
#if GNSS_TARGET!=GNSS_TARGET_ALL
 const int target=GNSS_TARGET;
 GnssController c;
 c.begin(settings(0),0);
 assert(c.state()==GnssController::State::Disabled && c.error()==GnssController::Error::NoProfile && !c.hasTx());
 for(int profile=1;profile<=6;++profile) {
   if(profile==target) continue;
   c.begin(settings(profile),0);
   feed(c,packet(10,4,V(70)),1);
   c.service(3600);
   assert(c.state()==GnssController::State::Failed && !c.hasTx());
 }
 c.begin(settings(target),0);
 assert(take(c)==packet(10,4));
 const char* other=target==1?"ZED-F9T":"NEO-M8T";
 V wrongModel(70);
 std::memcpy(wrongModel.data()+40,other,std::strlen(other));
 feed(c,packet(10,4,wrongModel),1);
 assert(c.error()==GnssController::Error::Identity && !c.hasTx());
 identify(c,target);
 configure(c,settings(target));
 pvt(c,90,19000);tp(c,90,1000);
 pvt(c,100,20000);tp(c,100,2000);
 assert(c.qualified(100));
 return 0;
#endif

 {GnssController c;
  assert(c.state()==GnssController::State::Disabled && c.error()==GnssController::Error::NoProfile);
  c.begin(settings(0),0);
  assert(c.state()==GnssController::State::Disabled && c.error()==GnssController::Error::NoProfile);
  identify(c,1);configure(c,settings(1));
  assert(c.error()==GnssController::Error::None);
  c.begin(settings(0),100);
  assert(c.error()==GnssController::Error::NoProfile && !c.qualified(100));
  identify(c,4);configure(c,settings(4));
  assert(c.error()==GnssController::Error::None);
 }
 {GnssController c;
  const auto check=[&](uint32_t now,uint16_t mask) {
   assert(c.failureMask(now)==mask && c.qualified(now)==(mask==0));
  };
  using namespace ReferenceFailure;
  check(0,ReceiverNotReady);
  identify(c,1);check(0,ReceiverNotReady);configure(c,settings(1));check(0,NavUnseen|TimePulseUnseen);
  pvt(c,90,19000);check(90,NavProgression|TimePulseUnseen);
  tp(c,90,1000,false);check(90,NavProgression|TimePulseProgression|TimePulseInvalid);
  pvt(c,100,20000);tp(c,100,2000);check(2600,0);check(2601,NavStale|TimePulseStale);
  pvt(c,2700,20000);tp(c,2700,1000);check(2700,NavStale|TimePulseStale);
  pvt(c,0xffffff00,21000);tp(c,0xffffff00,3000);check(0x100,0);
  ReferenceObservations out;c.readObservations(0x100,out);
  assert(out.navAge==512 && out.flags==ReferenceObservations::NavKnown);
  pvt(c,0x110,21000,false);check(0x110,NavInvalid);
  pvt(c,0x120,22000);tp(c,0x120,3000,false);check(0x120,TimePulseInvalid);
 }
 {GnssController c;
  c.begin(settings(1,1),0);take(c);V ver(70);memcpy(ver.data()+40,"NEO-M8T",7);
  feed(c,packet(10,4,ver),0);configure(c,settings(1,1));
  using namespace ReferenceFailure;
  assert(c.failureMask(0)==(NavUnseen|TimePulseUnseen|SurveyUnseen));
  pvt(c,90,99000);tp(c,90,81000);pvt(c,100,100000);tp(c,100,82000);
  assert(!c.qualified(100) && c.failureMask(100)==SurveyUnseen);
  svin(c,1,100,100000,1000001);assert(!c.qualified(100) && c.failureMask(100)==SurveyInvalid);
  svin(c,1,100,100000,1000000);assert(c.qualified(2600) && !c.failureMask(2600));
  pvt(c,2601,101000);tp(c,2601,83000);assert(!c.qualified(2601) && c.failureMask(2601)==SurveyStale);
 }
 checkConfigurationVariants();
 for(int profile=1;profile<=4;profile++) {GnssController c;identify(c,profile);configure(c,settings(profile));assert(!c.qualified(0));pvt(c,99,19000);tp(c,99,1000);assert(!c.qualified(99));pvt(c,100,20000);tp(c,100,2000);assert(c.qualified(100));assert(!c.qualified(2601));pvt(c,2700,20000);tp(c,2700,2000);assert(!c.qualified(2700));pvt(c,2800,21000);tp(c,2800,3000);assert(c.qualified(2800));tp(c,2900,3000,false);assert(!c.qualified(2900));tp(c,3000,3000,true);assert(!c.qualified(3000));tp(c,3100,4000);assert(c.qualified(3100));pvt(c,3200,1000);assert(c.qualified(3200));assert(!c.qualified(5401));}
 for(int profile:{1,2,4}) {GnssController c;auto s=settings(profile,1);c.begin(s,0);take(c);V ver(70);const char* n=profile==1?"NEO-M8T":profile==2?"NEO-F10T":"ZED-F9T";memcpy(ver.data()+40,n,strlen(n));feed(c,packet(10,4,ver),0);configure(c,s);pvt(c,99,99000);tp(c,99,81000);pvt(c,100,100000);tp(c,100,82000);svin(c,profile,100,100000,profile==4?10000:1000000);assert(c.qualified(100));svin(c,profile,200,101000,profile==4?10001:1000001);assert(!c.qualified(200));svin(c,profile,300,102000,0);assert(c.qualified(300));if(profile==4){svin(c,profile,3000,102000,0);pvt(c,3000,101000);tp(c,3000,83000);assert(!c.qualified(3000));}}
 {GnssController c;auto s=settings(1);c.begin(s,0);take(c);for(int i=1;i<=15;i++){c.service(i*1200);take(c);}assert(c.state()==GnssController::State::Failed&&c.error()==GnssController::Error::Timeout);}
 {GnssController c;c.begin(settings(1),0);take(c);V ver(70);memcpy(ver.data()+40,"ZED-F9T",7);feed(c,packet(10,4,ver),1);assert(c.error()==GnssController::Error::Identity);}
 {GnssController c;identify(c,2);take(c);feed(c,packet(5,0,{6,0x8a}),1);assert(c.error()==GnssController::Error::Nak);}
 {GnssController c;identify(c,2);V set=take(c);feed(c,packet(5,1,{6,0x8a}),1);take(c);V a={1,0,0,0};a.insert(a.end(),set.begin()+10,set.end()-2);a.back()^=1;feed(c,packet(6,0x8b,a),2);assert(c.error()==GnssController::Error::Readback);}
 {GnssController c;c.begin(settings(1),0);take(c);V v=packet(10,4,V(70));v.back()^=1;feed(c,v,1);assert(c.badFrames()==1);feed(c,{0xb5,0x62,1,2,0xff,0xff},2);assert(c.badFrames()==2);feed(c,{0xb5,0x62,1},3);c.service(300);assert(c.state()==GnssController::State::Identify);}
 {GnssController c;legacy_to_port(c);V p=legacy_port(c);p[0]=2;feed(c,packet(6,0,p),1);assert(c.error()==GnssController::Error::Readback);}
 {GnssController c;legacy_to_port(c);V p=legacy_port(c);put(p,8,115200);feed(c,packet(6,0,p),1);assert(c.error()==GnssController::Error::Readback);}
 {GnssController c;legacy_to_port(c);V p=legacy_port(c);feed(c,packet(6,0,p),1);take(c);feed(c,packet(5,1,{6,0}),2);take(c);p[14]=3;p[4]^=1;feed(c,packet(6,0,p),3);assert(c.error()==GnssController::Error::Readback);}
 {GnssController c;legacy_to_port(c);V p=legacy_port(c);feed(c,packet(6,0,p),1);take(c);feed(c,packet(5,0,{6,0}),2);assert(c.error()==GnssController::Error::Nak);}
 {GnssController c;legacy_to_port(c);V p=legacy_port(c);feed(c,packet(6,0,p),1);V set=take(c);feed(c,packet(5,1,{6,0}),2);take(c);p[14]=3;feed(c,packet(6,0,p),3);set=take(c);assert(set[3]==8);feed(c,packet(5,1,{6,8}),4);take(c);feed(c,packet(6,8,V(set.begin()+6,set.end()-2)),5);set=take(c);assert(set[3]==1);feed(c,packet(5,1,{6,1}),6);take(c);V answer(8);answer[0]=set[6];answer[1]=set[7];answer[2]=set[8];answer[3]=0;feed(c,packet(6,1,answer),7);assert(c.error()==GnssController::Error::Readback);}
 const GnssSettings invalidSettings[] = {
   settings(5), settings(6, 1), settings(6, 2), settings(7), settings(3, 1), settings(3, 2), settings(4, 3),
   {1, 0, 60, 1000001, 123, 456, 789},
   {2, 0, 60, 0, 123, 456, 789},
   {4, 1, 0, 100, 123, 456, 789},
   {4, 2, 60, 100, 0, 0, 0},
 };
 for (const auto& config : invalidSettings) {
   GnssController controller;
   controller.begin(config, 0);
   assert(controller.error() == GnssController::Error::InvalidSettings);
   assert(controller.state() == GnssController::State::Failed);
   assert(!controller.hasTx());
 }
 {ReferenceSelector r;r.begin(false,0xfffffff0);r.observe(true,0xfffffff5);r.observe(false,0xfffffffa);r.observe(true,4);assert(!r.stable());r.observe(true,33);assert(!r.stable());r.observe(true,34);assert(r.stable()&&r.external());}
 {GnssController c;identify(c,3);configure(c,settings(3));pvt(c,0,604799000);tp(c,0,604799000);pvt(c,1000,0);tp(c,1000,0);assert(c.qualified(1000));}
}
