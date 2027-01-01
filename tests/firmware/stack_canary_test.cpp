#include "StackCanary.h"
#include "SerialParser.h"

#include <cassert>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

char __heap_start;
void* __brkval;
bool interruptsEnabled = true;
namespace Tunables { uint8_t verbosity = 2; }

namespace {
constexpr uint8_t untouched = 0x11U;
uint8_t memory[128];
uintptr_t stack;
unsigned stackReads;
uint32_t now;
unsigned acquireAttempts, writeAttempts, releases;
bool formatterAvailable = true, writerAvailable = true, formatHeld;
char formatBuffer[CSV_PAYLOAD_MAX];
std::vector<std::string> reports;
}

uintptr_t fakeStackPointer() {
  assert(!interruptsEnabled);
  ++stackReads;
  return stack;
}

uint32_t platformMillis() { return now; }

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  assert(interruptsEnabled && !formatHeld && owner == FormatBufferOwner::StatusTelemetry);
  ++acquireAttempts;
  formatHeld = formatterAvailable;
  return formatHeld ? formatBuffer : nullptr;
}

bool trySendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* line) {
  assert(interruptsEnabled && formatHeld && owner == FormatBufferOwner::StatusTelemetry);
  assert(code == StatusCode::ProgressUpdate && line == formatBuffer);
  ++writeAttempts;
  if (!writerAvailable) return false;
  reports.emplace_back(line);
  return true;
}

void releaseFormatBuffer(FormatBufferOwner owner) {
  assert(interruptsEnabled && formatHeld && owner == FormatBufferOwner::StatusTelemetry);
  formatHeld = false;
  ++releases;
}

namespace {
void reportAt(uint32_t time) {
  now = time;
  StackCanary::reportAfterLoop();
}

#if ENABLE_STACK_CANARY_STS
constexpr uint32_t period = STACK_CANARY_REPORT_PERIOD_MS;
static_assert(period == EXPECTED_CANARY_PERIOD_MS, "Unexpected stack report period");

void checkPaint(unsigned begin, unsigned end) {
  assert(interruptsEnabled && stackReads == 1);
  for (unsigned index = 0; index < sizeof(memory); ++index) {
    const auto address = reinterpret_cast<uintptr_t>(memory + index);
    const uint8_t expected = index < begin || index >= end ? untouched :
        (address & 1U ? 0xA5U : 0x5AU);
    assert(memory[index] == expected);
  }
}

void checkReport(uint32_t time, unsigned painted, unsigned minimum, bool moved) {
  const std::string expected = "stack_canary,v=1,ms=" + std::to_string(time) +
      ",painted_bytes=" + std::to_string(painted) +
      ",untouched_min_bytes=" + std::to_string(minimum) +
      ",heap_moved=" + std::to_string(moved);
  assert(!reports.empty() && reports.back() == expected);
}

void checkCadenceAndLowWater() {
  constexpr unsigned bottom = 8, top = 104, paintEnd = top - 32;
  constexpr unsigned painted = paintEnd - bottom;
  __brkval = memory + bottom;
  stack = reinterpret_cast<uintptr_t>(memory + top);
  StackCanary::paintBeforeSetup();
  checkPaint(bottom, paintEnd);

  reportAt(period - 1);
  assert(acquireAttempts == 0);
  reportAt(period);
  checkReport(period, painted, painted, false);

  // First changed byte controls the minimum even for writes above it.
  auto& highChange = memory[bottom + 37];
  auto& lowChange = memory[bottom + 12];
  highChange ^= 1;
  reportAt(2 * period);
  checkReport(2 * period, painted, 37, false);

  lowChange ^= 1;
  __brkval = memory + bottom + 1;
  formatterAvailable = false;
  reportAt(3 * period);
  assert(acquireAttempts == 3 && releases == 2 && writeAttempts == 2);
  lowChange ^= 1;
  __brkval = memory + bottom;
  formatterAvailable = true;
  reportAt(3 * period + 1);
  assert(acquireAttempts == 3);
  reportAt(4 * period);
  checkReport(4 * period, painted, 12, true);

  writerAvailable = false;
  reportAt(5 * period);
  assert(acquireAttempts == 5 && releases == 4 && writeAttempts == 4 && reports.size() == 3);
  writerAvailable = true;
  reportAt(5 * period + 1);
  assert(acquireAttempts == 5);

  const uint32_t beforeWrap = UINT32_MAX - period / 2;
  const uint32_t afterWrap = beforeWrap + period;
  reportAt(beforeWrap);
  checkReport(beforeWrap, painted, 12, true);
  reportAt(afterWrap - 1);
  assert(reports.size() == 4);
  reportAt(afterWrap);
  checkReport(afterWrap, painted, 12, true);
  assert(stackReads == 1 && acquireAttempts == 7 && releases == 6);

  Tunables::verbosity = 1;
  reportAt(afterWrap + period);
  Tunables::verbosity = 0;
  reportAt(afterWrap + 2 * period);
  assert(acquireAttempts == 7 && reports.size() == 5);
  Tunables::verbosity = 2;
  reportAt(afterWrap + 3 * period);
  checkReport(afterWrap + 3 * period, painted, 12, true);
}
#endif
}

int main(int argc, char** argv) {
  assert(argc == 2);
  const std::string scenario = argv[1];
  std::memset(memory, untouched, sizeof(memory));
#if ENABLE_STACK_CANARY_STS
  if (scenario == "report") {
    checkCadenceAndLowWater();
    return 0;
  }
  if (scenario == "heap-start") {
    __brkval = nullptr;
    stack = reinterpret_cast<uintptr_t>(&__heap_start);
    StackCanary::paintBeforeSetup();
    checkPaint(0, 0);
    reportAt(period);
    checkReport(period, 0, 0, false);
    return 0;
  }
  constexpr unsigned bottom = 8;
  __brkval = memory + bottom;
  unsigned top = bottom + 32;
  unsigned painted = 0;
  if (scenario == "one-byte") {
    ++top;
    painted = 1;
  } else if (scenario == "below") {
    top = bottom - 1;
  } else {
    assert(scenario == "guard");
  }
  stack = reinterpret_cast<uintptr_t>(memory + top);
  StackCanary::paintBeforeSetup();
  checkPaint(bottom, bottom + painted);
  reportAt(period);
  checkReport(period, painted, painted, false);
#else
  assert(scenario == "disabled");
  __brkval = memory;
  stack = reinterpret_cast<uintptr_t>(memory + sizeof(memory));
  StackCanary::paintBeforeSetup();
  reportAt(UINT32_MAX);
  for (const auto byte : memory) assert(byte == untouched);
  assert(!stackReads && !acquireAttempts && !writeAttempts && !releases && reports.empty());
#endif
}
