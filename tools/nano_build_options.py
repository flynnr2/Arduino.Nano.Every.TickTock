"""Shared settings for Nano Every CLI builds and the Arduino IDE board."""
from typing import NamedTuple

F_CPU = "16000000L"
# Keep the AVR outlining in both languages to bound caller stack frames.
COMPILE_FLAGS = "-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once"
LINK_FLAGS = "-Wl,--gc-sections -Wl,--relax -flto"


class BuildProfile(NamedTuple):
    latency_diagnostics: bool
    every_event_traces: bool
    gnss_diagnostics: bool
    rmc_stats: bool = False


BUILD_PROFILES = {
    "production": BuildProfile(latency_diagnostics=True, every_event_traces=False, gnss_diagnostics=True),
    "capture-only": BuildProfile(latency_diagnostics=False, every_event_traces=False, gnss_diagnostics=False),
    "every-event": BuildProfile(latency_diagnostics=True, every_event_traces=True, gnss_diagnostics=True),
    "spike-only": BuildProfile(latency_diagnostics=True, every_event_traces=False, gnss_diagnostics=False),
    "gnss-stats": BuildProfile(latency_diagnostics=False, every_event_traces=False,
                               gnss_diagnostics=True, rmc_stats=True),
}
BUILD_PROFILES["latency-trace"] = BUILD_PROFILES["every-event"]
PROFILES = tuple(BUILD_PROFILES)
DEFAULT_PPS_UTC_WINDOW = (40, 850)
DEFAULT_GNSS_TARGET = "adafruit"
GNSS_TARGETS = {
    "adafruit": (5, "Adafruit"),
    "pps-only": (0, "PPS only"),
    "neo-m8t": (1, "NEO-M8T"),
    "neo-f10t": (2, "NEO-F10T"),
    "max-m10s": (3, "MAX-M10S"),
    "zed-f9t": (4, "ZED-F9T"),
    "max-m8q": (6, "MAX-M8Q"),
}


def build_defines(profile="production", pps_utc_window=DEFAULT_PPS_UTC_WINDOW,
                  stack_canary=True, buffer_diagnostics=True, gps_diags=None):
    if profile not in PROFILES:
        raise ValueError(f"Unknown build profile: {profile}")
    minimum, maximum = pps_utc_window
    if not 30 <= minimum < maximum <= 900:
        raise ValueError("PPS UTC window must satisfy 30 <= MIN < MAX <= 900 ms")
    options = BUILD_PROFILES[profile]
    if gps_diags is None:
        gps_diags = options.gnss_diagnostics
    return " ".join((
        f"-DENABLE_GNSS_DIAGNOSTICS={int(gps_diags)}",
        f"-DENABLE_TCB_LATENCY_DIAG={int(options.latency_diagnostics)}",
        f"-DENABLE_TCB_LATENCY_TRACE_ALL={int(options.every_event_traces)}",
        f"-DENABLE_RMC_STATS={int(options.rmc_stats)}",
        f"-DENABLE_STACK_CANARY_STS={int(stack_canary)}",
        f"-DENABLE_BUFFER_DIAGNOSTICS={int(buffer_diagnostics)}",
        f"-DPPS_UTC_MIN_MS={minimum}",
        f"-DPPS_UTC_MAX_MS={maximum}",
    ))
