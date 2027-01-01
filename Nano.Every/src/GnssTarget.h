#pragma once

#define GNSS_TARGET_ALL -1 // Host regression tests exercise both receiver protocols.
#define GNSS_TARGET_PPS_ONLY 0
#define GNSS_TARGET_NEO_M8T 1
#define GNSS_TARGET_NEO_F10T 2
#define GNSS_TARGET_MAX_M10S 3
#define GNSS_TARGET_ZED_F9T 4
#define GNSS_TARGET_ADAFRUIT 5
#define GNSS_TARGET_MAX_M8Q 6

constexpr bool gnssSupportsSurveyAndFixed(unsigned profile) {
  return profile == GNSS_TARGET_NEO_M8T || profile == GNSS_TARGET_NEO_F10T ||
         profile == GNSS_TARGET_ZED_F9T;
}

#ifndef ENABLE_GNSS_DIAGNOSTICS
#define ENABLE_GNSS_DIAGNOSTICS 1
#endif
#if ENABLE_GNSS_DIAGNOSTICS != 0 && ENABLE_GNSS_DIAGNOSTICS != 1
#error "ENABLE_GNSS_DIAGNOSTICS must be 0 or 1"
#endif

#ifndef ENABLE_GNSS_CONTROL
#define ENABLE_GNSS_CONTROL 1
#endif
#if ENABLE_GNSS_CONTROL != 0 && ENABLE_GNSS_CONTROL != 1
#error "ENABLE_GNSS_CONTROL must be 0 or 1"
#endif

#ifndef GNSS_TARGET
#if ENABLE_GNSS_CONTROL
#define GNSS_TARGET GNSS_TARGET_ADAFRUIT
#else
#define GNSS_TARGET GNSS_TARGET_PPS_ONLY
#endif
#endif

#if GNSS_TARGET < GNSS_TARGET_ALL || GNSS_TARGET > GNSS_TARGET_MAX_M8Q
#error "GNSS_TARGET must select pps-only or a supported receiver"
#endif
#if !ENABLE_GNSS_CONTROL && GNSS_TARGET != GNSS_TARGET_PPS_ONLY
#error "ENABLE_GNSS_CONTROL=0 requires GNSS_TARGET=0"
#endif
#if defined(__AVR__) && GNSS_TARGET == GNSS_TARGET_ALL
#error "Select a single GNSS_TARGET for AVR firmware"
#endif

#define GNSS_HAS_RECEIVER (GNSS_TARGET != GNSS_TARGET_PPS_ONLY)
#ifndef ENABLE_RMC_STATS
#define ENABLE_RMC_STATS 0
#endif
#if ENABLE_RMC_STATS != 0 && ENABLE_RMC_STATS != 1
#error "ENABLE_RMC_STATS must be 0 or 1"
#elif ENABLE_RMC_STATS && !GNSS_HAS_RECEIVER
#error "RMC statistics require a GNSS receiver"
#endif

#define GNSS_HAS_PMTK (GNSS_TARGET == GNSS_TARGET_ADAFRUIT || GNSS_TARGET == GNSS_TARGET_ALL)
#define GNSS_HAS_UBLOX (GNSS_HAS_RECEIVER && GNSS_TARGET != GNSS_TARGET_ADAFRUIT)

#if GNSS_TARGET == GNSS_TARGET_PPS_ONLY
#define GNSS_TARGET_NAME "pps-only"
#elif GNSS_TARGET == GNSS_TARGET_NEO_M8T
#define GNSS_TARGET_NAME "neo-m8t"
#elif GNSS_TARGET == GNSS_TARGET_NEO_F10T
#define GNSS_TARGET_NAME "neo-f10t"
#elif GNSS_TARGET == GNSS_TARGET_MAX_M10S
#define GNSS_TARGET_NAME "max-m10s"
#elif GNSS_TARGET == GNSS_TARGET_ZED_F9T
#define GNSS_TARGET_NAME "zed-f9t"
#elif GNSS_TARGET == GNSS_TARGET_ADAFRUIT
#define GNSS_TARGET_NAME "adafruit"
#elif GNSS_TARGET == GNSS_TARGET_MAX_M8Q
#define GNSS_TARGET_NAME "max-m8q"
#else
#define GNSS_TARGET_NAME "all"
#endif
