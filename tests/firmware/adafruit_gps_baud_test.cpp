#include "AdafruitGps.h"

#include <cassert>
#include <cstdint>
#include <cstdio>
#include <string>

namespace {
using State = AdafruitGps::State;
using Error = AdafruitGps::Error;
constexpr uint32_t targetBaud = 38400;
constexpr char identity[] = "PMTK705,AXN_2.10_3339_2012072601,5223,PA6H,1.0";
constexpr const char* schedule = ENABLE_GNSS_DIAGNOSTICS ? ",0,1,0,0,1,5,0,0,0,0,0,0,0,0,0,0,0,0,0" :
                                                           ",0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0";

std::string nmea(const std::string& body) {
  uint8_t checksum = 0;
  for (char byte : body) checksum ^= uint8_t(byte);
  char trailer[6];
  std::snprintf(trailer, sizeof(trailer), "*%02X\r\n", unsigned(checksum));
  return "$" + body + trailer;
}

struct SerialFixture {
  AdafruitGps gps;
  uint32_t now;
  uint32_t hostBaud;
  uint32_t deviceBaud;
  uint32_t txCompleteAt = 0;
  std::string inFlight;
  bool targetIdentified = false;
  bool sourceIdentified = false;
  bool extendedReadback = true;
  bool echoedInterval = true;
  bool badSchedule = false;
  bool wrongInterval = false;
  bool invalidIdentity = false;
  unsigned lostSwitches = 0;
  unsigned unsuccessfulProbes = 0;
  unsigned switches = 0;
  unsigned outputSets = 0;
  unsigned intervalSets = 0;
  unsigned bytesAtWrongRate = 0;

  explicit SerialFixture(uint32_t initialBaud, uint32_t startTime = 0)
      : now(startTime), deviceBaud(initialBaud) {
    gps.begin({5, 0, 0, 0, 0, 0, 0}, now);
    hostBaud = gps.baud();
    assert(hostBaud == targetBaud);
  }

  void input(const std::string& body, uint32_t lineBaud) {
    const auto frame = nmea(body);
    if (lineBaud != hostBaud) {
      bytesAtWrongRate += frame.size();
      return;
    }
    for (uint8_t byte : frame) gps.ingest(byte, now);
  }

  void finishTransmission() {
    const auto frame = inFlight;
    inFlight.clear();
    assert(frame.front() == '$' && frame.size() >= 6);
    const auto command = frame.substr(1, frame.size() - 6);
    assert(frame == nmea(command));
    if (hostBaud != deviceBaud) {
      assert(command == "PMTK605");
      ++unsuccessfulProbes;
      return;
    }
    if (command == "PMTK605") {
      sourceIdentified = true;
      if (hostBaud == targetBaud) targetIdentified = true;
      input(invalidIdentity ? "PMTK705,UNKNOWN,1234" : identity, deviceBaud);
    } else if (command == "PMTK251,38400") {
      assert(hostBaud != targetBaud && sourceIdentified && gps.state() == State::SwitchBaud);
      ++switches;
      // This ACK can reach the host at the old rate even if the switch fails.
      input("PMTK001,251,3", deviceBaud);
      if (switches > lostSwitches) deviceBaud = targetBaud;
    } else {
      assert(hostBaud == targetBaud && targetIdentified);
      if (command == std::string("PMTK314") + schedule) {
        ++outputSets;
        input("PMTK001,314,3", deviceBaud);
      } else if (command == "PMTK414") {
        std::string readback = std::string("PMTK514") + schedule;
        if (extendedReadback) readback += ",0,0,0";
        if (badSchedule) readback.back() = '1';
        input(readback, deviceBaud);
      } else {
        assert(command == "PMTK220,1000");
        ++intervalSets;
        input(wrongInterval ? "PMTK001,220,3,200"
                            : echoedInterval ? "PMTK001,220,3,1000" : "PMTK001,220,3",
              deviceBaud);
      }
    }
  }

  void step() {
    ++now;
    if (!inFlight.empty() && now == txCompleteAt) finishTransmission();
    gps.service(now, inFlight.empty());
    if (hostBaud != gps.baud()) {
      assert(inFlight.empty());
      hostBaud = gps.baud();
    }
    if (!inFlight.empty()) return;
    uint8_t byte;
    while (gps.takeTxByte(byte)) inFlight += char(byte);
    if (!inFlight.empty()) {
      // The driver queue empties before the last byte has left the wire.
      txCompleteAt = now + (inFlight.size() * 10000U + hostBaud - 1) / hostBaud;
    }
  }

  void runTo(State target) {
    for (unsigned waited = 0; waited < 30000 && gps.state() != target; ++waited) {
      assert(gps.state() != State::Failed);
      step();
    }
    assert(gps.state() == target);
  }

  void rmc(const char* time, char status = 'A') {
    input(std::string("GPRMC,") + time + "," + status +
          ",5100.000,N,00000.000,E,0.0,0.0,010126,,,A", deviceBaud);
  }

  void qualify() {
    assert(!gps.qualified(now));
    AdafruitGps::RmcFrame observation{};
    rmc("120000.00");
    assert(!gps.qualified(now) && gps.takeRmcFrame(observation) && observation.wholeActive());
    gps.acceptRmc(observation.second,now,false);
    for (unsigned ms = 0; ms < 1000; ++ms) step();
    rmc("120001.00");
    assert(!gps.qualified(now) && gps.takeRmcFrame(observation) && observation.wholeActive());
    gps.acceptRmc(observation.second,now,true);
    assert(gps.qualified(now));
  }

  void reboot(uint32_t newBaud) {
    deviceBaud = newBaud;
    sourceIdentified = targetIdentified = false;
    input("PMTK010,001", deviceBaud);
  }
};

void startingRates() {
  for (uint32_t initial : {38400, 9600, 115200, 57600, 19200, 4800, 14400}) {
    SerialFixture fixture(initial);
    fixture.extendedReadback = fixture.echoedInterval = initial != 14400;
    // A release response arriving at an unmatched baud cannot identify anything.
    if (initial != targetBaud) fixture.input(identity, initial);
    fixture.runTo(State::Ready);
    assert(fixture.hostBaud == targetBaud && fixture.deviceBaud == targetBaud);
    assert(fixture.outputSets == 1 && fixture.intervalSets == 1);
    assert(fixture.switches == unsigned(initial != targetBaud));
    if (initial != targetBaud) assert(fixture.unsuccessfulProbes && fixture.bytesAtWrongRate);
    fixture.qualify();
  }
  std::puts("PASS all seven starting rates and both configuration response layouts");
}

void switchRecovery() {
  SerialFixture fixture(9600, UINT32_MAX - 1800);
  fixture.lostSwitches = 1;
  fixture.runTo(State::Ready);
  assert(fixture.switches == 2 && fixture.gps.error() == Error::None);
  assert(fixture.outputSets == 1 && fixture.intervalSets == 1);

  SerialFixture failed(9600);
  failed.lostSwitches = 100;
  failed.runTo(State::Failed);
  assert(failed.switches == 3 && failed.gps.error() == Error::BaudVerification);
  assert(!failed.outputSets && !failed.intervalSets && !failed.gps.qualified(failed.now));
  std::puts("PASS switch retries, old-baud ACK rejection, and millisecond rollover");
}

void rebootRecovery() {
  for (uint32_t restartBaud : {38400, 9600}) {
    SerialFixture fixture(38400);
    fixture.runTo(State::Ready);
    fixture.qualify();
    fixture.reboot(restartBaud);
    if (restartBaud != targetBaud) {
      // Only the absence of matching-rate RMC identifies this reset.
      for (unsigned ms = 0; ms < 3000; ++ms) fixture.step();
      assert(!fixture.gps.qualified(fixture.now));
      fixture.runTo(State::Recover);
      assert(fixture.gps.error() == Error::ReceiverSilent);
      assert(fixture.bytesAtWrongRate);
    } else {
      assert(fixture.gps.state() == State::Recover);
      assert(fixture.gps.error() == Error::ReceiverRestart);
    }
    assert(!fixture.gps.qualified(fixture.now));
    fixture.runTo(State::Ready);
    assert(fixture.switches == unsigned(restartBaud != targetBaud));
    assert(fixture.outputSets == 2 && fixture.intervalSets == 2);
    fixture.qualify();
  }
  std::puts("PASS restart at target baud and silent fallback to factory baud");
}

void failsClosed() {
  SerialFixture missing(0);
  missing.runTo(State::Failed);
  assert(missing.gps.error() == Error::BaudDiscovery && missing.unsuccessfulProbes == 14);

  SerialFixture wrongDevice(38400);
  wrongDevice.invalidIdentity = true;
  wrongDevice.runTo(State::Failed);
  assert(wrongDevice.gps.error() == Error::Identity && !wrongDevice.outputSets);

  SerialFixture wrongSchedule(38400);
  wrongSchedule.badSchedule = true;
  wrongSchedule.runTo(State::Failed);
  assert(wrongSchedule.gps.error() == Error::Readback && !wrongSchedule.intervalSets);

  SerialFixture wrongInterval(38400);
  wrongInterval.wrongInterval = true;
  wrongInterval.runTo(State::Failed);
  assert(wrongInterval.gps.error() == Error::Nak);

  SerialFixture stalled(9600);
  stalled.runTo(State::SwitchBaud);
  uint8_t ignored;
  while (stalled.gps.takeTxByte(ignored)) {}
  stalled.gps.service(stalled.now + 1199, false);
  assert(stalled.gps.state() == State::SwitchBaud && stalled.gps.baud() == 9600);
  stalled.gps.service(stalled.now + 1200, false);
  assert(stalled.gps.error() == Error::TxStalled && stalled.gps.baud() == 9600);
  std::puts("PASS bounded refusal of missing or invalid receivers and a stalled UART");
}
}

int main() {
  startingRates();
  switchRecovery();
  rebootRecovery();
  failsClosed();
}
