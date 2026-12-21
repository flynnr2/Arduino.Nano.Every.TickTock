// Arduino UNO R4 WiFi bench fixture. Power the Uno through USB-C.
// Reviewed A.11 carrier: D6 -> J1 pin 4, Uno GND -> J1 pin 5.
// Leave J3 empty and JP5 open. Disconnect and insulate the photogate's
// blue signal wire before connecting D6.
//
// USB Serial at 115200, with a newline. Type "help" for commands.
// Startup defaults: LOW idle, 1250 us HIGH every 1000000 us, no drift or jitter.
// "synchronome on" selects a synthetic 30-swing profile.
// "run" restarts the selected profile and seed. "stop" drives D6 LOW.

#include <Arduino.h>
#include <Arduino_LED_Matrix.h>
#include <FspTimer.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

constexpr uint8_t kOutputPin = 6;
constexpr uint8_t kTimerChannel = 0; // 32-bit GPT0, with no timer output pin.
constexpr uint32_t kMinLevelUs = 100;
constexpr uint32_t kMinIntervalUs = 10000;
constexpr uint32_t kMaxIntervalUs = 10000000;
constexpr int32_t kDriftLimitPpm = 10000;
constexpr uint8_t kWobbleSlots = 3;
constexpr int32_t kMaxModulationUs = 100000;
constexpr char kWhitespace[] = " \t";

struct PulseShape {
  uint32_t intervalUs;
  uint32_t widthUs;
};

struct PhaseOffset {
  int16_t intervalUs;
  int16_t widthUs;
};

// Synthetic offsets for a Synchronome-style impulse cycle. Each row
// gives the interval ending at that passage and the passage's blocked width.
// Phase 0 is the wide crossing between the two long swings. The interval
// offsets sum to zero, so the selected base interval controls mean rate.
constexpr PhaseOffset kSynchronomeCycle[] = {
    {  -50,  350}, {1850, -350}, { -850,    0}, {1000,  100}, { -850,  -50},
    {  825, -150}, {-1050, -250}, {  775, -175}, { -975, -125}, {  850,  -50},
    { -950, -100}, { 825,  -75}, {-1025, -100}, { 825,  -50}, { -975,  -50},
    {  825,    0}, { -975, -50}, {  825,    0}, { -975,    0}, {  825,   25},
    { -975,    0}, { 825,   50}, { -975,   25}, { 825,   75}, { -975,   50},
    {  825,  100}, { -975,  75}, {  825,  125}, { -975,  100}, {  825,  150},
};
constexpr uint8_t kCycleLength = sizeof(kSynchronomeCycle) / sizeof(kSynchronomeCycle[0]);

struct Wobble {
  double frequency; // Hz or cycles per swing, depending on perSwing. Zero disables it.
  float intervalPeakUs;
  float widthPeakUs;
  bool perSwing;
};

struct Settings {
  PulseShape uniformShape;
  PulseShape synchronomeShape;
  int32_t driftPpmPerHour;
  uint32_t jitterUs;
  uint32_t seed;
  bool synchronome;
  int32_t beatIntervalUs;
  int32_t beatWidthUs;
  Wobble wobble[kWobbleSlots];
};

Settings settings{{1000000, 1250}, {1000000, 25100}, 0, 0, 1, false, 0, 0, {}};
FspTimer edgeTimer;
ArduinoLEDMatrix statusMatrix;
bool timerReady = false;
bool running = false;
bool outputFault = false;
bool panelReady = false;
bool panelEnabled = true;
volatile uint32_t crossingCount = 0;
uint32_t ticksPerUs = 0;

// The timer IRQ owns the pulse state while running. The command handler resets
// it only with the timer stopped and its interrupt disabled.
bool pulseHigh = false;
uint8_t nextPassage = 0;
uint32_t nextWidthTicks = 0;
uint32_t nextLowTicks = 0;
uint32_t halfWidthRemainder = 0;
uint64_t elapsedIdealTicks = 0;
double secondsPerTick = 0;
double wobblePhase[kWobbleSlots]{};
int32_t previousJitterUs = 0;
uint32_t randomState = 1;

const PulseShape &activeShape(const Settings &config) {
  return config.synchronome ? config.synchronomeShape : config.uniformShape;
}

int32_t relativeJitterTicks() {
  int32_t jitterUs = 0;
  if (settings.jitterUs > 0) {
    // xorshift32 gives the same sequence for the same nonzero seed.
    randomState ^= randomState << 13;
    randomState ^= randomState >> 17;
    randomState ^= randomState << 5;
    jitterUs = int32_t(randomState % (2 * settings.jitterUs + 1)) -
               int32_t(settings.jitterUs);
  }
  // Apply jitter to the pulse position, preserving width and preventing a
  // random walk away from the drifted schedule.
  const int32_t jitterTicks = (jitterUs - previousJitterUs) * int32_t(ticksPerUs);
  previousJitterUs = jitterUs;
  return jitterTicks;
}

// Sample each oscillator at the ending passage. Elapsed-time tones use the
// drifted profile time before wobble or jitter, so the injection does not
// feed back into its own phase. Signed peaks allow opposite-phase tests.
void applyWobble(double elapsedSeconds, bool advance, int64_t &interval, int64_t &width) {
  for (uint8_t i = 0; i < kWobbleSlots; ++i) {
    const Wobble &tone = settings.wobble[i];
    if (tone.frequency == 0) {
      continue;
    }
    if (advance) {
      wobblePhase[i] += tone.frequency * (tone.perSwing ? 1.0 : elapsedSeconds);
      wobblePhase[i] -= uint32_t(wobblePhase[i]);
    }
    const float waveTicks = cosf(6.28318530718f * float(wobblePhase[i])) * ticksPerUs;
    interval += lroundf(waveTicks * tone.intervalPeakUs);
    width += lroundf(waveTicks * tone.widthPeakUs);
  }
}

int64_t passageWidthTicks() {
  const PhaseOffset offset = settings.synchronome ? kSynchronomeCycle[nextPassage]
                                                  : PhaseOffset{0, 0};
  const int32_t side = nextPassage % 2 == 0 ? -1 : 1;
  return (int64_t(activeShape(settings).widthUs) + offset.widthUs +
          side * settings.beatWidthUs) * ticksPerUs;
}

void scheduleFollowingPulse() {
  const uint32_t previousWidth = nextWidthTicks;
  nextPassage = (nextPassage + 1) % kCycleLength;
  const int32_t phaseIntervalUs = settings.synchronome ? kSynchronomeCycle[nextPassage].intervalUs : 0;
  const int32_t side = nextPassage % 2 == 0 ? -1 : 1;
  const int64_t baseTicks = (int64_t(activeShape(settings).intervalUs) +
                             phaseIntervalUs + side * settings.beatIntervalUs) * ticksPerUs;
  int64_t idealTicks = baseTicks;
  if (settings.driftPpmPerHour != 0) {
    const int64_t elapsedMs = elapsedIdealTicks / (ticksPerUs * 1000U);
    const int64_t driftPpb = constrain(
        elapsedMs * settings.driftPpmPerHour / 3600,
        -int64_t(kDriftLimitPpm) * 1000, int64_t(kDriftLimitPpm) * 1000);
    idealTicks += baseTicks * driftPpb / 1000000000;
  }
  elapsedIdealTicks += idealTicks;
  int64_t midpointInterval = idealTicks;
  int64_t width = passageWidthTicks();
  applyWobble(idealTicks * secondsPerTick, true, midpointInterval, width);
  midpointInterval += relativeJitterTicks();
  nextWidthTicks = uint32_t(width);
  // Time the swing between pulse midpoints. Carry half ticks forward so
  // odd-width pulses do not accumulate a rounding error in the cadence.
  const uint32_t widthSum = previousWidth + nextWidthTicks + halfWidthRemainder;
  nextLowTicks = uint32_t(midpointInterval - widthSum / 2);
  halfWidthRemainder = widthSum % 2;
}

void onEdge(timer_callback_args_t *) {
  pulseHigh = !pulseHigh;
  digitalWrite(kOutputPin, pulseHigh ? HIGH : LOW);

  // GPT loads its buffered period at overflow, before it calls this ISR.
  // Queue the duration of the level after the one we just drove.
  edgeTimer.set_period(pulseHigh ? nextLowTicks : nextWidthTicks);
  if (pulseHigh) {
    ++crossingCount;
  } else {
    scheduleFollowingPulse();
  }
}

bool stopOutput() {
  running = false;
  if (!timerReady) {
    return false;
  }
  edgeTimer.disable_overflow_irq();
  const bool stopped = edgeTimer.stop();
  digitalWrite(kOutputPin, LOW);
  return stopped;
}

bool startOutput(const Settings &nextSettings) {
  outputFault = true;
  if (!stopOutput()) {
    return false;
  }
  settings = nextSettings;
  pulseHigh = false;
  // Align the first driven impulse to crossing 30 of a restarted run.
  nextPassage = settings.synchronome ? 1 : kCycleLength - 1;
  int64_t firstWidth = passageWidthTicks();
  int64_t unusedInterval = 0;
  memset(wobblePhase, 0, sizeof(wobblePhase));
  applyWobble(0, false, unusedInterval, firstWidth);
  const uint32_t firstWidthTicks = uint32_t(firstWidth);
  nextWidthTicks = firstWidthTicks;
  halfWidthRemainder = 0;
  elapsedIdealTicks = 0;
  previousJitterUs = 0;
  randomState = settings.seed;
  scheduleFollowingPulse();

  // While stopped, set_period loads both the active and buffered periods and
  // resets the counter. The first overflow starts the first full HIGH pulse.
  if (!edgeTimer.set_period(firstWidthTicks)) {
    return false;
  }
  edgeTimer.enable_overflow_irq();
  running = edgeTimer.start();
  outputFault = !running;
  return running;
}

void updatePanel() {
  if (!panelReady) {
    return;
  }
  enum Glyph : uint8_t { Blank, Stopped, Uniform, Synchronome, Fault };
  constexpr uint8_t glyphs[][5] = {
      {0b00000, 0b00000, 0b00000, 0b00000, 0b00000}, // blank
      {0b11011, 0b11011, 0b11011, 0b11011, 0b11011}, // pause
      {0b10001, 0b10001, 0b10001, 0b10001, 0b01110}, // U
      {0b01111, 0b10000, 0b01110, 0b00001, 0b11110}, // S
      {0b00100, 0b00100, 0b00100, 0b00000, 0b00100}, // !
  };
  static uint32_t lastCrossing = 0;
  static uint32_t lastCrossingMs = 0;
  static bool flash = false;
  static uint8_t previousFrame = 0xff;
  const uint32_t now = millis();
  const uint32_t count = crossingCount;
  if (running && count != lastCrossing) {
    lastCrossingMs = now;
    flash = true;
  }
  lastCrossing = count;
  if (!running || now - lastCrossingMs >= 80) {
    flash = false;
  }

  Glyph glyph = Blank;
  bool wobble = false;
  if (panelEnabled) {
    glyph = outputFault ? Fault : Stopped;
    if (running) {
      glyph = settings.synchronome ? Synchronome : Uniform;
      for (const Wobble &tone : settings.wobble) {
        wobble |= tone.frequency > 0;
      }
    }
  }
  const bool activity = panelEnabled && flash;
  const uint8_t frameKey = glyph | (activity ? 0x08 : 0) | (wobble ? 0x10 : 0);
  if (frameKey == previousFrame) {
    return;
  }
  previousFrame = frameKey;

  uint8_t frame[8][12]{};
  for (uint8_t row = 0; row < 5; ++row) {
    for (uint8_t col = 0; col < 5; ++col) {
      frame[row + 1][col + 1] = (glyphs[glyph][row] >> (4 - col)) & 1;
    }
  }
  // Upper-right wave marks a configured wobble. Lower-right dot stretches
  // each crossing to a visible flash, becoming steady at high pulse rates.
  frame[1][9] = frame[1][10] = frame[2][8] = frame[2][11] = wobble;
  frame[5][9] = frame[5][10] = frame[6][9] = frame[6][10] = activity;
  statusMatrix.renderBitmap(frame, 8, 12);
}

void printStatus() {
  const PulseShape &shape = activeShape(settings);
  Serial.print(running ? "running" : "stopped");
  Serial.print(" interval_us=");
  Serial.print(shape.intervalUs);
  Serial.print(" width_us=");
  Serial.print(shape.widthUs);
  Serial.print(" drift_ppm_per_hour=");
  Serial.print(settings.driftPpmPerHour);
  Serial.print(" jitter_us=");
  Serial.print(settings.jitterUs);
  Serial.print(" seed=");
  Serial.print(settings.seed);
  Serial.print(" synchronome=");
  Serial.print(settings.synchronome ? "on" : "off");
  Serial.print(" beat_interval_us=");
  Serial.print(settings.beatIntervalUs);
  Serial.print(" beat_width_us=");
  Serial.print(settings.beatWidthUs);
  Serial.print(" panel=");
  Serial.println(panelReady ? (panelEnabled ? "on" : "off") : "unavailable");
  for (uint8_t i = 0; i < kWobbleSlots; ++i) {
    const Wobble &tone = settings.wobble[i];
    if (tone.frequency > 0) {
      Serial.print("wobble ");
      Serial.print(i + 1);
      Serial.print(tone.perSwing ? " swing " : " hz ");
      Serial.print(tone.frequency, 9);
      Serial.print(' ');
      Serial.print(tone.intervalPeakUs, 3);
      Serial.print(' ');
      Serial.println(tone.widthPeakUs, 3);
    }
  }
}

void applySettings(const Settings &nextSettings) {
  const PulseShape &shape = activeShape(nextSettings);
  int64_t shortestInterval = shape.intervalUs;
  int64_t narrowestWidth = shape.widthUs;
  int64_t widestWidth = shape.widthUs;
  // Bound over every passage, then allow for all oscillators peaking together.
  for (uint8_t phase = 0; phase < kCycleLength; ++phase) {
    const PhaseOffset offset = nextSettings.synchronome ? kSynchronomeCycle[phase]
                                                        : PhaseOffset{0, 0};
    const int32_t side = phase % 2 == 0 ? -1 : 1;
    const int64_t interval = int64_t(shape.intervalUs) + offset.intervalUs +
                             side * nextSettings.beatIntervalUs;
    const int64_t width = int64_t(shape.widthUs) + offset.widthUs + side * nextSettings.beatWidthUs;
    shortestInterval = min(shortestInterval, interval);
    narrowestWidth = min(narrowestWidth, width);
    widestWidth = max(widestWidth, width);
  }
  if (nextSettings.driftPpmPerHour < 0) {
    shortestInterval = shortestInterval * (1000000 - kDriftLimitPpm) / 1000000;
  }
  for (const Wobble &tone : nextSettings.wobble) {
    shortestInterval -= int64_t(ceilf(fabsf(tone.intervalPeakUs)));
    const int64_t widthSwing = int64_t(ceilf(fabsf(tone.widthPeakUs)));
    narrowestWidth -= widthSwing;
    widestWidth += widthSwing;
  }
  if (narrowestWidth < kMinLevelUs ||
      shortestInterval - 2 * int64_t(nextSettings.jitterUs) - widestWidth < kMinLevelUs) {
    Serial.println("ERR combined settings must leave at least 100 us HIGH and 100 us LOW");
    return;
  }
  if (!startOutput(nextSettings)) {
    Serial.println("ERR could not start GPT0");
    return;
  }
  printStatus();
}

bool readIntegers(char *argument, char *&save, int64_t *values, size_t count) {
  for (size_t i = 0; i < count; ++i) {
    if (argument == nullptr) {
      return false;
    }
    char *end = nullptr;
    values[i] = strtoll(argument, &end, 10);
    if (end == argument || *end != '\0') {
      return false;
    }
    argument = strtok_r(nullptr, kWhitespace, &save);
  }
  return argument == nullptr;
}

bool readDecimal(const char *argument, double &value) {
  if (argument == nullptr) {
    return false;
  }
  char *end = nullptr;
  value = strtod(argument, &end);
  return end != argument && *end == '\0' && isfinite(value);
}

bool readWobble(char *argument, char *&save, Settings &nextSettings) {
  if (argument == nullptr) {
    return false;
  }
  char *basis = strtok_r(nullptr, kWhitespace, &save);
  if (strcmp(argument, "clear") == 0 && basis == nullptr) {
    for (Wobble &tone : nextSettings.wobble) {
      tone = {};
    }
    return true;
  }
  char *end = nullptr;
  const long slot = strtol(argument, &end, 10);
  if (end == argument || *end != '\0' || slot < 1 || slot > kWobbleSlots || basis == nullptr) {
    return false;
  }
  Wobble &tone = nextSettings.wobble[slot - 1];
  if (strcmp(basis, "off") == 0 && strtok_r(nullptr, kWhitespace, &save) == nullptr) {
    tone = {};
    return true;
  }
  const bool perSwing = strcmp(basis, "swing") == 0;
  double frequency, intervalPeak, widthPeak;
  if ((!perSwing && strcmp(basis, "hz") != 0) ||
      !readDecimal(strtok_r(nullptr, kWhitespace, &save), frequency) ||
      !readDecimal(strtok_r(nullptr, kWhitespace, &save), intervalPeak) ||
      !readDecimal(strtok_r(nullptr, kWhitespace, &save), widthPeak) ||
      strtok_r(nullptr, kWhitespace, &save) != nullptr ||
      frequency <= 0 || frequency > (perSwing ? 0.5 : 50.0) ||
      fabs(intervalPeak) > kMaxModulationUs || fabs(widthPeak) > kMaxModulationUs) {
    return false;
  }
  tone = {frequency, float(intervalPeak), float(widthPeak), perSwing};
  return true;
}

void handleCommand(char *line) {
  char *save = nullptr;
  const char *command = strtok_r(line, kWhitespace, &save);
  if (command == nullptr) {
    return;
  }
  char *argument = strtok_r(nullptr, kWhitespace, &save);
  if (strcmp(command, "run") == 0) {
    Settings nextSettings = settings;
    if (argument != nullptr) {
      // All arguments are decimal integers. Validate the full set together so
      // invalid timings cannot interrupt an existing run.
      int64_t values[5];
      if (!readIntegers(argument, save, values, 5)) {
        Serial.println("ERR run expects five decimal integers; type help");
        return;
      }
      const int64_t interval = values[0];
      const int64_t width = values[1];
      const int64_t drift = values[2];
      const int64_t jitter = values[3];
      const int64_t seed = values[4];
      if (interval < kMinIntervalUs || interval > kMaxIntervalUs ||
          width < kMinLevelUs || width >= interval || drift < -kDriftLimitPpm ||
          drift > kDriftLimitPpm || jitter < 0 || jitter >= interval ||
          seed < 1 || seed > UINT32_MAX) {
        Serial.println("ERR settings out of range; type help");
        return;
      }
      PulseShape &shape = nextSettings.synchronome ? nextSettings.synchronomeShape
                                                   : nextSettings.uniformShape;
      shape = {uint32_t(interval), uint32_t(width)};
      nextSettings.driftPpmPerHour = int32_t(drift);
      nextSettings.jitterUs = uint32_t(jitter);
      nextSettings.seed = uint32_t(seed);
    }
    applySettings(nextSettings);
  } else if (strcmp(command, "synchronome") == 0 && argument != nullptr &&
             (strcmp(argument, "on") == 0 || strcmp(argument, "off") == 0) &&
             strtok_r(nullptr, kWhitespace, &save) == nullptr) {
    Settings nextSettings = settings;
    nextSettings.synchronome = strcmp(argument, "on") == 0;
    applySettings(nextSettings);
  } else if (strcmp(command, "beat") == 0) {
    int64_t values[2];
    if (!readIntegers(argument, save, values, 2) ||
        values[0] < -kMaxModulationUs || values[0] > kMaxModulationUs ||
        values[1] < -kMaxModulationUs || values[1] > kMaxModulationUs) {
      Serial.println("ERR beat <interval_offset_us> <width_offset_us>");
      return;
    }
    Settings nextSettings = settings;
    nextSettings.beatIntervalUs = int32_t(values[0]);
    nextSettings.beatWidthUs = int32_t(values[1]);
    applySettings(nextSettings);
  } else if (strcmp(command, "wobble") == 0) {
    Settings nextSettings = settings;
    if (!readWobble(argument, save, nextSettings)) {
      Serial.println("ERR wobble <slot> <hz|swing> <frequency> <interval_peak_us> <width_peak_us>");
      return;
    }
    applySettings(nextSettings);
  } else if (strcmp(command, "panel") == 0 && argument != nullptr &&
             (strcmp(argument, "on") == 0 || strcmp(argument, "off") == 0) &&
             strtok_r(nullptr, kWhitespace, &save) == nullptr) {
    panelEnabled = strcmp(argument, "on") == 0;
    printStatus();
  } else if (strcmp(command, "stop") == 0 && argument == nullptr) {
    outputFault = !stopOutput();
    printStatus();
  } else if (strcmp(command, "status") == 0 && argument == nullptr) {
    printStatus();
  } else if (strcmp(command, "help") == 0 && argument == nullptr) {
    Serial.println("run <interval_us> <width_us> <drift_ppm_per_hour> <jitter_us> <seed>");
    Serial.println("Example: run 1000000 1250 60 20 42");
    Serial.println("Interval 10000..10000000 us. Width and LOW time at least 100 us.");
    Serial.println("Drift -10000..10000 ppm/hour, clamped to +/-1% of the base interval.");
    Serial.println("Jitter shifts each pulse by up to +/-jitter_us. Seed 1..4294967295.");
    Serial.println("synchronome on selects the 30-swing shape (default width 25100 us).");
    Serial.println("synchronome off selects the uniform shape. Each remembers its run timings.");
    Serial.println("beat <interval_offset_us> <width_offset_us> alternates +/- offsets.");
    Serial.println("wobble <slot> <hz|swing> <frequency> <interval_peak_us> <width_peak_us>");
    Serial.println("Example: wobble 1 swing 0.35 3 0.9 (0.35 cycles per swing).");
    Serial.println("Slots 1..3. wobble <slot> off disables one. wobble clear disables all.");
    Serial.println("Modulation commands restart the pulse train and keep drift and jitter.");
    Serial.println("panel on|off shows or blanks the status display without restarting pulses.");
    Serial.println("run restarts with current settings. stop holds LOW. status shows settings.");
  } else {
    Serial.println("ERR unknown command or arguments; type help");
  }
}

void setup() {
  pinMode(kOutputPin, OUTPUT);
  digitalWrite(kOutputPin, LOW);
  Serial.begin(115200);

  ticksPerUs = R_FSP_SystemClockHzGet(FSP_PRIV_CLOCK_PCLKD) / 1000000U;
  secondsPerTick = 1.0 / (ticksPerUs * 1000000U);
  // The core reserves GPT0 for PWM, which this standalone sketch does not use.
  FspTimer::force_use_of_pwm_reserved_timer();
  timerReady = edgeTimer.begin(TIMER_MODE_PERIODIC, GPT_TIMER, kTimerChannel,
                               activeShape(settings).widthUs * ticksPerUs, 0,
                               TIMER_SOURCE_DIV_1, onEdge) &&
               edgeTimer.setup_overflow_irq(3) && edgeTimer.open();
  // Start the display after reserving GPT0. The matrix library uses a
  // separate scan timer at its default priority, below the pulse IRQ.
  panelReady = statusMatrix.begin();
  if (!startOutput(settings)) {
    Serial.println("ERR could not start GPT0");
  }
  updatePanel();
}

void loop() {
  static char line[96];
  static size_t length = 0;
  static bool tooLong = false;

  while (Serial.available() > 0) {
    const char ch = char(Serial.read());
    if (ch == '\r' || ch == '\n') {
      if (tooLong) {
        Serial.println("ERR command too long");
      } else if (length > 0) {
        line[length] = '\0';
        handleCommand(line);
      }
      length = 0;
      tooLong = false;
    } else if (length < sizeof(line) - 1) {
      line[length++] = ch;
    } else {
      tooLong = true;
    }
  }
  updatePanel();
}
