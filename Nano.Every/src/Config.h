#pragma once

#include <Arduino.h>
#include "BufferDiagnosticsConfig.h"

/******************************************************************************/
// Timebase configuration
// 0: firmware-owned TCB0 timing; 1: Arduino core TCB3-backed millis()/delay().
// Capture timestamps use the shared TCB0 domain in either mode.
#ifndef USE_ARDUINO_TIMEBASE
#define USE_ARDUINO_TIMEBASE 0
#endif

#if ((USE_ARDUINO_TIMEBASE) != 0) && ((USE_ARDUINO_TIMEBASE) != 1)
#error "USE_ARDUINO_TIMEBASE must be 0 or 1"
#endif

// Build-time firmware clock contract:
// - F_CPU remains the Arduino/core toolchain contract.
// - MAIN_CLOCK_HZ is the firmware's semantic source of truth for nominal
//   timer/CPU tick rate assumptions used in runtime math and telemetry.
// External main clock mode is a boot-time-only option for Nano Every /
// ATmega4809 EXTCLK use and must match the board build's F_CPU.
#ifndef USE_EXTCLK_MAIN
#define USE_EXTCLK_MAIN 1
#endif

#if ((USE_EXTCLK_MAIN) != 0) && ((USE_EXTCLK_MAIN) != 1)
#error "USE_EXTCLK_MAIN must be 0 or 1"
#endif

#ifndef EXTCLK_PRESWITCH_DELAY_MS
#define EXTCLK_PRESWITCH_DELAY_MS 25U
#endif

// Bounded boot-time poll iterations for MCLKSTATUS.SOSC to clear after selecting
// EXTCLK. This is a deterministic loop bound (no millis()/timer dependency).
#ifndef EXTCLK_SOSC_CLEAR_POLL_ITERATIONS
#define EXTCLK_SOSC_CLEAR_POLL_ITERATIONS 60000U
#endif

#ifndef ENABLE_EXTCLK_HANDOFF_DIAG_STS
#define ENABLE_EXTCLK_HANDOFF_DIAG_STS 0 // extra snapshot; also requires ENABLE_CLOCK_DIAG_STS
#endif

#if ((ENABLE_EXTCLK_HANDOFF_DIAG_STS) != 0) && ((ENABLE_EXTCLK_HANDOFF_DIAG_STS) != 1)
#error "ENABLE_EXTCLK_HANDOFF_DIAG_STS must be 0 or 1"
#endif

#ifndef MAIN_CLOCK_HZ
#define MAIN_CLOCK_HZ F_CPU
#endif

static_assert(static_cast<uint32_t>(MAIN_CLOCK_HZ) == static_cast<uint32_t>(F_CPU),
              "MAIN_CLOCK_HZ must match F_CPU");

#ifndef DISABLE_ARDUINO_TCB3_TIMEBASE
#define DISABLE_ARDUINO_TCB3_TIMEBASE ((USE_ARDUINO_TIMEBASE) ? 0 : 1)
#endif

#if ((DISABLE_ARDUINO_TCB3_TIMEBASE) != 0) && ((DISABLE_ARDUINO_TCB3_TIMEBASE) != 1)
#error "DISABLE_ARDUINO_TCB3_TIMEBASE must be 0 or 1"
#endif

#if (USE_ARDUINO_TIMEBASE == 1) && (DISABLE_ARDUINO_TCB3_TIMEBASE == 1)
#error "Cannot disable Arduino TCB3 timebase while USE_ARDUINO_TIMEBASE=1"
#endif

#ifndef ENABLE_CLOCK_DIAG_STS
#define ENABLE_CLOCK_DIAG_STS 0 // opt-in forensic STS records at startup/replay
#endif
/******************************************************************************/

// Reject obsolete build commands rather than silently ignoring retired selectors.
#ifdef DUAL_PPS_PROFILING
#error "DUAL_PPS_PROFILING has been retired; remove it from build flags"
#endif
#ifdef SAMPLE_DIAGNOSTIC_DETAIL
#error "SAMPLE_DIAGNOSTIC_DETAIL has been retired; remove it from build flags"
#endif
#ifdef ENABLE_ENV_SENSORS
#error "ENABLE_ENV_SENSORS has been retired; remove it from build flags"
#endif
#ifdef ENABLE_ENV_SHT4X
#error "ENABLE_ENV_SHT4X has been retired; remove it from build flags"
#endif
#ifdef ENABLE_ENV_BMP280
#error "ENABLE_ENV_BMP280 has been retired; remove it from build flags"
#endif

#ifdef ENABLE_MEMORY_TELEMETRY_STS
#error "ENABLE_MEMORY_TELEMETRY_STS has been retired; remove it from build flags"
#endif
#ifdef MEMORY_TELEMETRY_PERIOD_MS
#error "MEMORY_TELEMETRY_PERIOD_MS has been retired; remove it from build flags"
#endif
#ifdef ENABLE_MEMORY_LOW_WATER_WARN_STS
#error "ENABLE_MEMORY_LOW_WATER_WARN_STS has been retired; remove it from build flags"
#endif
#ifdef MEMORY_LOW_WATER_WARN_BYTES
#error "MEMORY_LOW_WATER_WARN_BYTES has been retired; remove it from build flags"
#endif
#ifdef ENABLE_ADAFRUIT_PPS_UTC
#error "ENABLE_ADAFRUIT_PPS_UTC has been retired; remove it from build flags"
#endif
#ifdef ADAFRUIT_PPS_UTC_MIN_MS
#error "ADAFRUIT_PPS_UTC_MIN_MS has been retired; use PPS_UTC_MIN_MS"
#endif
#ifdef ADAFRUIT_PPS_UTC_MAX_MS
#error "ADAFRUIT_PPS_UTC_MAX_MS has been retired; use PPS_UTC_MAX_MS"
#endif

/******************************************************************************/
// Removed report paths cannot be restored by old compiler flags.
#ifdef ENABLE_DIAGNOSTIC_TELEMETRY
#error "ENABLE_DIAGNOSTIC_TELEMETRY has been retired; remove it from build flags"
#endif
#ifdef PPS_TUNING_TELEMETRY
#error "PPS_TUNING_TELEMETRY has been retired; remove it from build flags"
#endif
#ifdef ENABLE_PPS_BASELINE_TELEMETRY
#error "ENABLE_PPS_BASELINE_TELEMETRY has been retired; remove it from build flags"
#endif
#ifdef ENABLE_PPS_DETAILED_METRICS
#error "ENABLE_PPS_DETAILED_METRICS has been retired; remove it from build flags"
#endif
#ifdef PPS_TUNE_WIN_SIZE
#error "PPS_TUNE_WIN_SIZE has been retired; remove it from build flags"
#endif
#ifdef ENABLE_PERIODIC_FLUSH
#error "ENABLE_PERIODIC_FLUSH has been retired; remove it from build flags"
#endif
#ifdef FLUSH_PERIOD_MS
#error "FLUSH_PERIOD_MS has been retired; remove it from build flags"
#endif

#ifndef ENABLE_TCB_LATENCY_DIAG
#define ENABLE_TCB_LATENCY_DIAG 1 // capture-latency summaries and traces
#endif

#ifndef ENABLE_STACK_CANARY_STS
#define ENABLE_STACK_CANARY_STS 1 // report the minimum untouched stack watermark
#endif

#if ENABLE_STACK_CANARY_STS != 0 && ENABLE_STACK_CANARY_STS != 1
#error "ENABLE_STACK_CANARY_STS must be 0 or 1"
#endif

#ifndef STACK_CANARY_REPORT_PERIOD_MS
#define STACK_CANARY_REPORT_PERIOD_MS 10000UL
#endif

#if STACK_CANARY_REPORT_PERIOD_MS == 0 || STACK_CANARY_REPORT_PERIOD_MS > 0x7FFFFFFFUL
#error "STACK_CANARY_REPORT_PERIOD_MS must be in [1, 2147483647]"
#endif

#ifndef ENABLE_TCB_LATENCY_TRACE_ALL
#define ENABLE_TCB_LATENCY_TRACE_ALL 0
#endif

// Only every-event tracing carries raw capture diagnostics in the CPS row.
#define CPS_HAS_CAPTURE_DIAGNOSTICS (ENABLE_TCB_LATENCY_DIAG && ENABLE_TCB_LATENCY_TRACE_ALL)

#ifndef TCB_LATENCY_SPIKE_THRESHOLD_CYCLES
#define TCB_LATENCY_SPIKE_THRESHOLD_CYCLES 160U
#endif

#ifndef TCB_LATENCY_SUMMARY_PERIOD_MS
#define TCB_LATENCY_SUMMARY_PERIOD_MS 5000UL
#endif

#ifndef TCB_LATENCY_TRACE_RING_SIZE
#define TCB_LATENCY_TRACE_RING_SIZE 16U
#endif

#if ((ENABLE_TCB_LATENCY_DIAG) != 0) && ((ENABLE_TCB_LATENCY_DIAG) != 1)
#error "ENABLE_TCB_LATENCY_DIAG must be 0 or 1"
#endif

#if ((ENABLE_TCB_LATENCY_TRACE_ALL) != 0) && ((ENABLE_TCB_LATENCY_TRACE_ALL) != 1)
#error "ENABLE_TCB_LATENCY_TRACE_ALL must be 0 or 1"
#endif

#if ((TCB_LATENCY_SPIKE_THRESHOLD_CYCLES) == 0) || ((TCB_LATENCY_SPIKE_THRESHOLD_CYCLES) > 65535U)
#error "TCB_LATENCY_SPIKE_THRESHOLD_CYCLES must be in [1, 65535]"
#endif

#if (TCB_LATENCY_TRACE_RING_SIZE == 0U) || ((TCB_LATENCY_TRACE_RING_SIZE & (TCB_LATENCY_TRACE_RING_SIZE - 1U)) != 0U)
#error "TCB_LATENCY_TRACE_RING_SIZE must be a non-zero power-of-two"
#endif

#ifndef ENABLE_RESTART_BREADCRUMBS
#define ENABLE_RESTART_BREADCRUMBS 0 // opt-in retained restart/supply context
#endif

#if ((ENABLE_RESTART_BREADCRUMBS) != 0) && ((ENABLE_RESTART_BREADCRUMBS) != 1)
#error "ENABLE_RESTART_BREADCRUMBS must be 0 or 1"
#endif
/******************************************************************************/

/******************************************************************************/
#ifndef ENABLE_PERIODIC_SERIAL_DIAG_STS
#define ENABLE_PERIODIC_SERIAL_DIAG_STS 0 // opt-in periodic STS transport counters
#endif

#ifndef SERIAL_DIAG_PERIOD_MS
#define SERIAL_DIAG_PERIOD_MS 5000UL // periodic serial diagnostics cadence when ENABLE_PERIODIC_SERIAL_DIAG_STS=1
#endif
/******************************************************************************/

#ifndef CLI_ALLOW_MUTATIONS
#define CLI_ALLOW_MUTATIONS 1 // 1=allow set/reset CLI commands, 0=read-only command surface
#endif

#ifndef STARTUP_SERIAL_SETTLE_MS
#define STARTUP_SERIAL_SETTLE_MS 1200UL // delay after setup init to let serial consumers attach before startup emission
#endif

#ifndef STARTUP_FULL_REPLAY_RETRY_DELAY_MS
#define STARTUP_FULL_REPLAY_RETRY_DELAY_MS 3000UL // bounded one-shot full startup replay backup delay after initial startup contract
#endif

/******************************************************************************/
// Foreground fairness budgets: cap burst draining per loop pass to avoid starving
// command handling and periodic housekeeping when capture bursts occur.
constexpr uint8_t TCB_LATENCY_BUDGET_PER_LOOP = 4U;

#ifndef PPS_PROCESS_BUDGET_PER_LOOP
#define PPS_PROCESS_BUDGET_PER_LOOP 4U
#endif

#ifndef PERIOD_PROCESS_BUDGET_PER_LOOP
#ifdef SWING_PROCESS_BUDGET_PER_LOOP
// Compatibility with existing build profiles that configure period records per pass.
#define PERIOD_PROCESS_BUDGET_PER_LOOP SWING_PROCESS_BUDGET_PER_LOOP
#else
#define PERIOD_PROCESS_BUDGET_PER_LOOP 2U
#endif
#endif
/******************************************************************************/

#ifndef FW_VERSION
#define FW_VERSION "0.0.0-dev"
#endif

#ifndef GIT_SHA
#define GIT_SHA "unknown"
#endif

// Ring-depth defaults (all must remain power-of-two for mask arithmetic).
constexpr uint8_t  RING_SIZE_PERIOD_RECORDS         = 8;       // completed period record ring depth (slower-rate queue than edge capture)
constexpr uint8_t  RING_SIZE_IR_SENSOR              = 32;      // IR edge ring depth (4x period-record depth to absorb ISR bursts)
constexpr uint8_t  RING_SIZE_PPS                    = 8;       // PPS capture ring depth
constexpr uint8_t  PPS_FAST_SHIFT_DEFAULT           = 3;       // fast EWMA gain (~8 s)
constexpr uint8_t  PPS_SLOW_SHIFT_DEFAULT           = 8;       // slow EWMA gain (~4.3 min)
constexpr uint8_t  PPS_SHIFT_MIN                    = 1;       // smallest supported EWMA shift
constexpr uint8_t  PPS_SHIFT_MAX                    = 15;      // largest supported EWMA shift on AVR
constexpr uint16_t PPS_BLEND_LO_PPM_DEFAULT         = 50;      // prefer the slow estimate below this R threshold
constexpr uint16_t PPS_BLEND_HI_PPM_DEFAULT         = 150;     // prefer the fast estimate above this R threshold
constexpr uint16_t PPS_LOCK_R_PPM_DEFAULT           = 175;     // max frequency error to enter DISCIPLINED
constexpr uint16_t PPS_LOCK_MAD_TICKS_DEFAULT       = 600;     // max MAD residual ticks to enter DISCIPLINED
constexpr uint16_t PPS_UNLOCK_R_PPM_DEFAULT         = 300;     // frequency error threshold to leave DISCIPLINED
constexpr uint16_t PPS_UNLOCK_MAD_TICKS_DEFAULT     = 900;     // MAD residual ticks threshold to leave DISCIPLINED
constexpr uint8_t  PPS_LOCK_COUNT_MIN               = 1;       // minimum good-sample streak needed to lock
constexpr uint8_t  PPS_LOCK_COUNT_MAX               = 60;      // maximum accepted good-sample streak setting
constexpr uint8_t  PPS_LOCK_COUNT_DEFAULT           = 30;      // default good-sample streak needed to lock
constexpr uint8_t  PPS_UNLOCK_COUNT_DEFAULT         = 5;       // default bad-sample streak needed to unlock
constexpr uint16_t PPS_HOLDOVER_MS_DEFAULT          = 60000;   // HOLDOVER dwell before dropping to FREE_RUN
constexpr uint16_t PPS_STALE_MS_DEFAULT             = 2200;    // PPS freshness timeout for processed queued samples
constexpr uint16_t PPS_ISR_STALE_MS_DEFAULT         = 2200;    // PPS freshness timeout for ISR edge/counter activity
constexpr uint16_t PPS_CFG_REEMIT_DELAY_MS_DEFAULT  = 2000;    // delay before re-emitting PPS config after boot
constexpr uint16_t PPS_ACQUIRE_MIN_MS_DEFAULT       = 60000;   // minimum ACQUIRE dwell before DISCIPLINED
constexpr uint32_t PPS_METROLOGY_GRACE_MS_DEFAULT   = 120000UL; // metrology export grace after mild DISCIPLINED->ACQUIRE unlock

// SRAM budget guardrail table (ATmega4809 has tight SRAM constraints):
// - period records: sizeof(PeriodRecord) * RING_SIZE_PERIOD_RECORDS   (asserted in PeriodAssembler.cpp)
// - edge queue: sizeof(EdgeEvent) * RING_SIZE_IR_SENSOR    (asserted in PendulumCapture.cpp)
// - PPS queue:  sizeof(PpsCapture) * RING_SIZE_PPS         (asserted in PendulumCapture.cpp)

// Select the receiver protocol and model compiled into the image.
#include "GnssTarget.h"

// Provisional RMC start lag measured with the 38400-baud PMTK profile.
// Independent validation of absolute UTC association remains open.
#ifndef PPS_UTC_MIN_MS
#define PPS_UTC_MIN_MS 40
#endif
#ifndef PPS_UTC_MAX_MS
#define PPS_UTC_MAX_MS 850
#endif
static_assert(PPS_UTC_MIN_MS >= 30 && PPS_UTC_MIN_MS < PPS_UTC_MAX_MS &&
                  PPS_UTC_MAX_MS <= 900,
              "PPS UTC window must satisfy 30 <= MIN < MAX <= 900 ms");

// Admission tolerance for one fractional RMC during established PPS discipline.
#ifndef RMC_RECOVERY_TOLERANCE_MS
#define RMC_RECOVERY_TOLERANCE_MS 1
#endif
static_assert(RMC_RECOVERY_TOLERANCE_MS >= 0 && RMC_RECOVERY_TOLERANCE_MS < 500,
              "RMC recovery tolerance must be in [0, 500) ms");

namespace Tunables {
  // Session only. Never stored in the configuration journal or settings snapshot.
  constexpr uint8_t VERBOSITY_NORMAL = 1;
  constexpr uint8_t VERBOSITY_FULL = 2;
  extern uint8_t verbosity;
  inline bool periodicTimingReports() { return verbosity >= VERBOSITY_NORMAL; }
  inline bool fullDiagnostics() { return verbosity == VERBOSITY_FULL; }

  extern uint8_t opticalBlockedHigh;
#if GNSS_TARGET == GNSS_TARGET_ALL
  extern uint8_t receiverProfile; // Host tests exercise multiple drivers.
#else
  constexpr uint8_t receiverProfile = GNSS_TARGET;
#endif
  extern uint8_t receiverTimingMode;
  extern uint8_t externalPpsQualified;
  extern uint32_t surveyMinSeconds;
  extern uint32_t positionAccuracyCm;
  extern int32_t fixedXcm;
  extern int32_t fixedYcm;
  extern int32_t fixedZcm;

  extern uint8_t   ppsFastShift;           // fast PPS EWMA shift
  extern uint8_t   ppsSlowShift;           // slow PPS EWMA shift
  extern uint16_t  ppsBlendLoPpm;          // lower drift threshold for slow-blend preference
  extern uint16_t  ppsBlendHiPpm;          // upper drift threshold for fast-blend preference
  extern uint16_t  ppsLockRppm;            // max frequency error to enter DISCIPLINED
  extern uint16_t  ppsLockMadTicks;        // max MAD residual ticks to enter DISCIPLINED
  extern uint16_t  ppsUnlockRppm;          // frequency error threshold to leave DISCIPLINED
  extern uint16_t  ppsUnlockMadTicks;      // MAD residual ticks threshold to leave DISCIPLINED
  extern uint8_t   ppsLockCount;           // consecutive good PPS samples required to lock
  extern uint8_t   ppsUnlockCount;         // consecutive bad PPS samples required to unlock
  extern uint16_t  ppsHoldoverMs;          // holdover dwell before dropping to FREE_RUN
  extern uint16_t  ppsStaleMs;             // PPS freshness timeout for processed queued PPS samples
  extern uint16_t  ppsIsrStaleMs;          // PPS freshness timeout for ISR edge/count changes
  extern uint16_t  ppsConfigReemitDelayMs; // startup delay before re-emitting PPS config
  extern uint16_t  ppsAcquireMinMs;        // minimum ACQUIRE dwell before DISCIPLINED
  extern uint32_t  ppsMetrologyGraceMs;    // hold last-good slow export briefly after mild unlock

  uint8_t ppsFastShiftActive();
  uint8_t ppsSlowShiftActive();
  uint16_t ppsBlendLoPpmActive();
  uint16_t ppsBlendHiPpmActive();
  uint16_t ppsLockRppmActive();
  uint16_t ppsLockMadTicksActive();
  uint16_t ppsUnlockRppmActive();
  uint16_t ppsUnlockMadTicksActive();
  uint8_t ppsLockCountActive();
  uint8_t ppsUnlockCountActive();
  uint16_t ppsHoldoverMsActive();
  uint16_t ppsStaleMsActive();
  uint16_t ppsIsrStaleMsActive();
  uint16_t ppsConfigReemitDelayMsActive();
  uint16_t ppsAcquireMinMsActive();
  uint32_t ppsMetrologyGraceMsActive();
  void normalizePpsTunables();
  void restoreDefaults();
}

struct TunableConfig {
  uint8_t opticalBlockedHigh;
  uint8_t receiverProfile;
  uint8_t receiverTimingMode;
  uint8_t externalPpsQualified;
  uint32_t surveyMinSeconds;
  uint32_t positionAccuracyCm;
  int32_t fixedXcm;
  int32_t fixedYcm;
  int32_t fixedZcm;

  uint32_t  seq;

  uint16_t  ppsBlendLoPpm;
  uint16_t  ppsBlendHiPpm;
  uint16_t  ppsLockRppm;
  uint16_t  ppsLockMadTicks;     // persisted MAD residual ticks threshold for lock
  uint16_t  ppsUnlockRppm;
  uint16_t  ppsUnlockMadTicks;   // persisted MAD residual ticks threshold for unlock
  uint16_t  ppsHoldoverMs;
  uint16_t  ppsStaleMs;
  uint16_t  ppsIsrStaleMs;
  uint16_t  ppsConfigReemitDelayMs;
  uint16_t  ppsAcquireMinMs;
  uint32_t  ppsMetrologyGraceMs;
  uint16_t  crc16;

  uint8_t   ppsFastShift;
  uint8_t   ppsSlowShift;
  uint8_t   ppsLockCount;
  uint8_t   ppsUnlockCount;
};
