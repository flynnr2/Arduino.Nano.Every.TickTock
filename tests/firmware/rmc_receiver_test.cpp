#include "RmcReceiver.h"
#include <assert.h>
#include <stdio.h>
#include <string>

namespace {
bool feed(RmcReceiver& receiver, const std::string& wire, uint32_t now, bool monitor=true) {
  bool completed=false;
  for (const auto byte:wire) completed=receiver.ingest(byte,now,monitor);
  return completed;
}

std::string frame(const char* payload) {
  uint8_t checksum=0;
  for (const auto* p=payload;*p;++p) checksum^=uint8_t(*p);
  char suffix[6];
  snprintf(suffix,sizeof(suffix),"*%02X\r\n",unsigned(checksum));
  return std::string("$")+payload+suffix;
}
}

int main() {
  RmcReceiver receiver;
  RmcReceiver::RmcFrame observation{};
  const auto utc0=frame("GNRMC,000000.000000,A,0,N,0,E,0,0,010100,,");
  const auto utc1=frame("GPRMC,000001.00,A,0,N,0,E,0,0,010100,,");

  assert(feed(receiver,utc0,100,false));
  assert(receiver.hasRmcHeader() && !receiver.takeRmcFrame(observation));
  assert(feed(receiver,frame("GNGSA,A,3"),101));
  assert(!receiver.hasRmcHeader() && !receiver.takeRmcFrame(observation));
  assert(feed(receiver,utc0,102));
  assert(receiver.takeRmcFrame(observation) && observation.wholeActive());
  assert(observation.second==0 && observation.parse==RmcParseOutcome::FirstAccepted);
  receiver.acceptRmc(observation.second,102,false);

  assert(!feed(receiver,"$GNRMC,000001",900));
  assert(receiver.collecting());
  receiver.interruptFrame(true);
  assert(!receiver.collecting());
  assert(receiver.takeRmcFrame(observation) && !observation.timestampKnown());
  assert(observation.parse==RmcParseOutcome::MalformedFrame);
  assert(receiver.rxEvidence()==RmcRxEvidence::IncompleteFrame && receiver.badFrames()==0);
  assert(receiver.takeStreamFault() && !receiver.takeStreamFault());
  receiver.clearRxEvidence();

  assert(feed(receiver,utc1,1102));
  assert(receiver.takeRmcFrame(observation) && observation.wholeActive());
  assert(observation.second==1 && observation.parse==RmcParseOutcome::Consecutive);
  receiver.acceptRmc(observation.second,1102,true);
  assert(receiver.navigationFailureMask(1102)==0 && receiver.qualified(1102));
  assert(receiver.navigationFailureMask(3603)==ReferenceFailure::NavStale);
  assert(!receiver.qualified(3603));
  const auto peak=receiver.rxHighWater();
  receiver.reset();
  assert(receiver.rxHighWater()==peak && receiver.navigationFailureMask(1102)==ReferenceFailure::NavUnseen);

  assert(!feed(receiver,"$GNRMC,000001",0xFFFFFF00));
  receiver.service(0xFFFFFFFA,true);
  assert(receiver.collecting());
  receiver.service(0xFFFFFFFB,true);
  assert(!receiver.collecting() && receiver.takeRmcFrame(observation));
  assert(observation.parse==RmcParseOutcome::MalformedFrame);
}
