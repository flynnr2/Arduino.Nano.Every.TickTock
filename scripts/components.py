"""Shared source ownership, validation consumers, and bounded deployment impact."""
from __future__ import annotations



SUITES = ("analysis", "firmware", "capture", "historical", "pi", "tooling", "publication")
FIRMWARE_TESTS = {
    "test_adafruit_gps.py", "test_buffer_diagnostics.py", "test_build_identity.py",
    "test_capture_protocol.py", "test_capture_startup.py", "test_csv_formatter.py",
    "test_firmware_parity.py", "test_forensic_replay.py", "test_gnss_controller.py",
    "test_latency_diagnostics.py", "test_install_nano_ide.py", "test_nano_build.py", "test_optical_polarity.py",
    "test_platform_time.py", "test_pps_firmware.py", "test_serial_cooperative.py",
    "test_stack_canary.py", "test_timing_reference.py", "test_uart_diagnostics.py",
}
HISTORICAL_TESTS = {"test_analysis.py"}
CAPTURE_TESTS = {"test_nano_capture.py"}
REVIEW_BROWSER_TESTS = ("tests/pooled_review/test_selection_ui.js",
                        "tests/pooled_review/test_variation_ui.js",
                        "tests/test_swing_variation_display.cjs")
# These modules retain historical APIs. Shared profile/timescale consumers still
# run through the current analysis group when these sources change.
HISTORICAL_SOURCES = (
    "historical_cli", "canonical_v2", "artifacts", "allan", "columns", "config", "derive",
    "filters", "load", "pcps", "pcps_health", "phasefold", "planner", "modules", "profile",
    "quality", "schema", "stats", "timeline", "pipeline", "plots", "report", "longrun",
    "manifest", "results", "yamlutil", "io", "__init__",
)
TOOL_TESTS = {"test_components.py", "test_doc_audit.py", "test_markdown_tables.py", "test_validation.py", "test_validation_workflow.py", "test_nano_validation.py"}

# Source ownership and validation consumers share this stdlib-only registry.
# Deployment permissions remain bounded by the existing activation contracts.
COMPONENTS = {
    "analysis-python": dict(paths=(), requires=(), python=(), dashboard=(), suites=("analysis",)),
    "pi-python": dict(paths=(), requires=(), python=(), dashboard=(), suites=("pi",)),
    "dashboard": dict(paths=(), requires=(), python=(), dashboard=(), dashboard_all=True),
    "analysis": dict(
        paths=(), prefixes=("pendulum_analysis/", "profiles/", "examples/synthetic/"),
        requires=("analysis-python", "analysis-contracts", "pi-offline-consumers", "review-ui"),
        python=("tests/test_nano_capture.py",), dashboard=(),
    ),
    "pi": dict(
        paths=(), prefixes=("Raspberry.Pi/",),
        requires=("pi-python", "dashboard", "pi-consumers"), python=(), dashboard=(),
    ),
    "pi-consumers": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/test_render_prepared_response.py",),
    ),
    "firmware": dict(
        paths=(), prefixes=("Nano.Every/", "tests/firmware/", "tools/capture_reconstruction/"),
        requires=("firmware-host", "wire-contracts"), python=(), dashboard=(), nano=True,
    ),
    "capture": dict(
        paths=("tools/nano_capture.py", "tests/test_nano_capture.py"), prefixes=("tests/test_capture",),
        requires=("wire-contracts",), python=(), dashboard=(), suites=("capture",),
    ),
    "recording-format": dict(
        paths=("Raspberry.Pi/pendulum_pi/protocol.py", "Raspberry.Pi/pendulum_pi/recording.py"),
        requires=("analysis", "pi", "firmware-host", "historical-analysis", "wire-contracts"), python=(), dashboard=(),
    ),
    "tooling": dict(
        paths=tuple(f"tests/{name}" for name in sorted(TOOL_TESTS)),
        requires=(), python=(), dashboard=(), suites=("tooling",),
    ),
    "publication": dict(
        paths=("publish-snapshot.sh",), prefixes=("publication/",),
        requires=(), python=(), dashboard=(), suites=("publication",),
    ),
    "docs": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/test_doc_audit.py", "tests/test_markdown_tables.py"),
    ),
    "nano-validation": dict(
        paths=(), requires=(), dashboard=(), nano=True,
        python=("tests/test_nano_validation.py",),
    ),
    "derive-pps-utc": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/test_derive_pps_utc.py", "tests/test_nano_capture.py"),
    ),
    "swing-forecast-replay": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/raspberry_pi/test_forecast.py",),
    ),
    "nano-ide-installer": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/test_install_nano_ide.py",),
    ),
    "nano-buffer-decoder": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/test_buffer_diagnostics.py",),
    ),
    "web-assets": dict(
        paths=(), requires=(),
        python=("tests/raspberry_pi/test_web.py",),
        dashboard=("tests/raspberry_pi/test_dashboard.cjs",),
    ),
    "pi-web": dict(
        paths=("Raspberry.Pi/pendulum_pi/web.py", "Raspberry.Pi/pendulum_pi/service_health.py"),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-static": dict(
        paths=(), prefixes=("Raspberry.Pi/pendulum_pi/static/",),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-history": dict(
        paths=("Raspberry.Pi/pendulum_pi/history.py",),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-storage": dict(
        paths=("Raspberry.Pi/pendulum_pi/storage.py",),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-analysis-runtime": dict(
        paths=("Raspberry.Pi/pendulum_pi/analysis.py",),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-runtime-context": dict(
        paths=("pendulum_analysis/operator_context.py",), requires=("analysis", "pi"), python=(), dashboard=(),
    ),
    "pi-runtime-density": dict(
        paths=("pendulum_analysis/air_density.py",), requires=("analysis", "pi"), python=(), dashboard=(),
    ),
    "logbook-ui": dict(
        paths=("Raspberry.Pi/pendulum_pi/static/logbook.js",),
        requires=("web-assets",), python=(),
        dashboard=("tests/raspberry_pi/test_logbook_ui.cjs", "tests/raspberry_pi/test_charts.cjs"),
    ),
    "analysis-contracts": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/raspberry_pi/test_analysis_pipeline.py", "tests/raspberry_pi/test_results.py",
                "tests/raspberry_pi/test_history.py", "tests/raspberry_pi/test_storage_integration.py",
                "tests/raspberry_pi/test_acquisition.py"),
    ),
    "logbook": dict(
        paths=("Raspberry.Pi/pendulum_pi/logbook.py",),
        requires=("logbook-ui", "analysis-contracts"),
        python=("tests/raspberry_pi/test_logbook.py",), dashboard=(),
    ),
    "pi-thingspeak": dict(
        paths=("Raspberry.Pi/pendulum_pi/thingspeak.py",), requires=("web-assets",), dashboard=(),
        python=("tests/raspberry_pi/test_thingspeak.py", "tests/raspberry_pi/test_thingspeak_integration.py",
                "tests/raspberry_pi/test_thingspeak_deploy.py", "tests/raspberry_pi/test_saved_views.py",
                "tests/raspberry_pi/test_results.py"),
    ),
    "pi-gps": dict(
        paths=("Raspberry.Pi/pendulum_pi/gps_health.py",),
        requires=("pi-time-health",), python=(), dashboard=(),
    ),
    "pi-enrichment": dict(
        paths=("Raspberry.Pi/pendulum_pi/service.py",),
        requires=("pi",), python=(), dashboard=(),
    ),
    "pi-time-health": dict(
        paths=("Raspberry.Pi/pendulum_pi/time_health.py",),
        requires=("analysis-contracts", "web-assets"), dashboard=("tests/raspberry_pi/test_live.cjs",),
        python=("tests/raspberry_pi/test_time_health.py", "tests/raspberry_pi/test_gps_health.py",
                "tests/raspberry_pi/test_gpsd_nmea_integration.py",
                "tests/raspberry_pi/test_priming.py", "tests/raspberry_pi/test_oled_transfer.py",
                "tests/raspberry_pi/test_thingspeak.py", "tests/raspberry_pi/test_thingspeak_integration.py",
                "tests/raspberry_pi/test_saved_views.py", "tests/raspberry_pi/test_rebuild.py",
                "tests/raspberry_pi/test_recording_policy.py", "tests/raspberry_pi/test_data_compatibility.py"),
    ),
    "firmware-host": dict(paths=(), requires=(), python=(), dashboard=(), suites=("firmware",)),
    "historical-analysis": dict(paths=(), requires=(), python=(), dashboard=(), suites=("historical",)),
    "review-ui": dict(paths=(), requires=(), python=(), dashboard=REVIEW_BROWSER_TESTS),
    "offline-report": dict(paths=(), requires=("analysis-python", "review-ui"), python=(), dashboard=()),
    "pi-offline-consumers": dict(
        paths=(), requires=("pi-consumers",), dashboard=(),
        python=tuple("tests/raspberry_pi/test_" + name + ".py" for name in
                     ("phase", "response", "response_history", "prepared_response", "earthquakes")),
    ),
    "example-inputs": dict(
        paths=("examples/operator-context.json", "examples/station-reference.json"),
        prefixes=("examples/csv-formats/",), requires=(),
        python=("tests/test_examples.py",), dashboard=(),
    ),
    "wire-contracts": dict(
        paths=(), requires=("analysis-contracts", "web-assets", "example-inputs"),
        dashboard=("tests/raspberry_pi/test_live.cjs", "tests/raspberry_pi/test_cycle.cjs",
                   "tests/raspberry_pi/test_response.cjs"),
        python=("tests/test_capture_protocol.py", "tests/test_nano_capture.py", "tests/test_build_identity.py",
                "tests/test_suite.py",
                "tests/test_timescale_integration.py", "tests/test_midpoint_timing.py",
                "tests/test_diagnostic_evidence.py", "tests/test_diagnostic_contention.py",
                "tests/test_pps_presentation_refresh.py", "tests/test_pps_timescale.py",
                "tests/raspberry_pi/test_data_compatibility.py", "tests/raspberry_pi/test_recording_policy.py",
                "tests/raspberry_pi/test_build_metadata_compatibility.py", "tests/raspberry_pi/test_nano_tunables.py",
                "tests/raspberry_pi/test_web.py", "tests/raspberry_pi/test_timing_diagnostics.py",
                "tests/raspberry_pi/test_priming.py"),
    ),
    "pi-cycle-ui": dict(
        paths=(), requires=("web-assets",), python=(),
        dashboard=("tests/raspberry_pi/test_cycle.cjs", "tests/raspberry_pi/test_response.cjs",
                   "tests/raspberry_pi/test_charts.cjs"),
    ),
    "pi-motion-ui": dict(
        paths=(), requires=("web-assets",), python=("tests/raspberry_pi/test_motion.py",),
        dashboard=("tests/raspberry_pi/test_motion.cjs", "tests/raspberry_pi/test_charts.cjs"),
    ),
    "pi-motion": dict(
        paths=("Raspberry.Pi/pendulum_pi/motion_logger.py", "Raspberry.Pi/pendulum_pi/motion_recording.py"),
        requires=("pi",), dashboard=(),
        python=("tests/raspberry_pi/test_motion_logger.py", "tests/raspberry_pi/test_motion_recording.py",
                "tests/raspberry_pi/test_i2c_deploy.py", "tests/raspberry_pi/test_installer.py"),
    ),
    "pi-motion-unit": dict(
        paths=("Raspberry.Pi/deploy/pendulum-motion.service",),
        requires=("pi-motion",), dashboard=(), python=(),
    ),
    "pi-sensors": dict(
        paths=("Raspberry.Pi/pendulum_pi/peripherals.py",),
        requires=("pi",), dashboard=(),
        python=("tests/raspberry_pi/test_peripherals.py", "tests/raspberry_pi/test_sensor_history.py"),
    ),
    "pi-oled": dict(
        paths=("Raspberry.Pi/pendulum_pi/oled.py", "Raspberry.Pi/pendulum_pi/font5x7.py"),
        requires=("pi",), dashboard=(),
        python=("tests/raspberry_pi/test_peripherals.py", "tests/raspberry_pi/test_oled_transfer.py"),
    ),
    "pi-platform": dict(
        paths=(), requires=(), dashboard=(),
        python=("tests/raspberry_pi/test_backup_schedule.py", "tests/raspberry_pi/test_macos_backup_run.py"),
    ),
}


VALIDATION_PATHS = {
    **{"tests/" + name: ("firmware-host",) for name in FIRMWARE_TESTS},
    **{"tests/" + name: ("historical-analysis",) for name in HISTORICAL_TESTS},
    **{"pendulum_analysis/" + name + ".py": ("analysis", "historical-analysis")
       for name in HISTORICAL_SOURCES},
    "tools/build_nano.py": ("firmware",),
    "tools/nano_core_overlay.py": ("firmware",),
    "tools/nano_build_options.py": ("firmware", "nano-validation"),
    "tools/install_nano_ide.py": ("nano-ide-installer",),
    "tests/test_install_nano_ide.py": ("nano-ide-installer",),
    "Docs/Nano.Every/boards.local.txt": ("nano-ide-installer",),
    "Docs/Nano.Every/Nano_Every_Setup.md": ("nano-ide-installer",),
    "tools/nano_buffer_diagnostics.py": ("nano-buffer-decoder",),
    "tests/test_buffer_diagnostics.py": ("nano-buffer-decoder",),
    **{name: ("offline-report",) for name in REVIEW_BROWSER_TESTS},
    "scripts/doc_audit.py": ("docs",),
    "scripts/markdown_tables.py": ("docs",),
    **{test: ("docs",) for test in COMPONENTS["docs"]["python"]},
    **{name: ("pi-consumers",) for name in
       ("tools/render_prepared_response.py", "tools/prepared_response_viewer.js")},
    "scripts/nano_validation.py": ("nano-validation",),
    "tools/derive_pps_utc.py": ("derive-pps-utc",),
    "tools/swing_forecast_replay.py": ("swing-forecast-replay",),
    "tests/firmware_helpers.py": ("firmware-host",),
    "pendulum_analysis/pps/firmware_parity.py": ("analysis", "firmware-host", "historical-analysis"),
    "pendulum_analysis/defaults.yaml": ("analysis", "historical-analysis"),
    "pendulum_analysis/measurement_csv.py": ("analysis", "wire-contracts", "historical-analysis"),
    "Raspberry.Pi/pendulum_pi/static/cycle.js": ("pi-cycle-ui",),
    "Raspberry.Pi/pendulum_pi/static/motion.js": ("pi-motion-ui",),
    "tests/raspberry_pi/cycle_fixture.cjs": ("pi-cycle-ui",),
    **{name: ("pi-platform",) for name in
       ("Raspberry.Pi/deploy/install-backup-schedule.py", "Raspberry.Pi/deploy/macos-backup-run.py",
        "tests/raspberry_pi/test_backup_schedule.py")},
}
VALIDATION_PREFIXES = {
    "pendulum_analysis/pps/": ("analysis", "historical-analysis"),
    "pendulum_analysis/profiles/": ("analysis", "historical-analysis"),
    "profiles/": ("analysis", "historical-analysis"),
    "examples/synthetic/": ("analysis", "historical-analysis"),
    "pendulum_analysis/review/": ("offline-report",),
    "tests/pooled_review/": ("offline-report",),
    "tests/fixtures/nano_capture/": ("capture",),
    "tests/golden/": ("analysis", "historical-analysis"),
}


def validation_owners(path):
    """Additional check ownership; never grants deployment or backup permissions."""
    if path in VALIDATION_PATHS:
        return VALIDATION_PATHS[path]
    matches = [prefix for prefix in VALIDATION_PREFIXES if path.startswith(prefix)]
    return VALIDATION_PREFIXES[max(matches, key=len)] if matches else ()


# Bare systemd service names; the optional publisher may be absent or disabled.
SERVICE_NAMES = ("i2c-recovery", "raw", "acquire", "analyze", "sensors", "motion", "oled", "web", "storage", "thingspeak")
SELECTIVE_ORDER = ("acquire", "analyze", "web", "sensors", "motion", "oled", "storage", "thingspeak")


def route_name(targets):
    """Canonical CLI spelling, including the original analysis-web alias."""
    selected = set(targets)
    if not selected <= set(SELECTIVE_ORDER):
        raise ValueError("Unknown selective deployment target")
    name = "-".join(service for service in SELECTIVE_ORDER if service in selected)
    return name.replace("analyze-web", "analysis-web") or "none"


def route_policy(route):
    if route == "full":
        return dict(targets=SERVICE_NAMES, restarts=SERVICE_NAMES)
    targets = () if route == "none" else tuple(route.replace("analysis-web", "analyze-web").split("-"))
    if route_name(targets) != route:
        raise ValueError("Invalid deployment route or target order")
    return dict(targets=targets, restarts=tuple(name for name in targets if name != "thingspeak"))


# Validation dependency expansion does not grant deployment permissions. Only
# the source-owning component supplies deployment impact for a changed file.
for _definition in COMPONENTS.values():
    _definition["deployment"] = dict(services=(), route="none")
for _name in ("pi", "recording-format"):
    COMPONENTS[_name]["deployment"] = dict(services=SERVICE_NAMES, route="full")
for _name in ("pi-web", "pi-static", "pi-history", "logbook-ui"):
    COMPONENTS[_name]["deployment"] = dict(services=("web",), route="web")
for _name in ("logbook", "pi-runtime-context"):
    COMPONENTS[_name]["deployment"] = dict(services=("analyze", "web"), route="analysis-web")
COMPONENTS["pi-storage"]["deployment"] = dict(services=("storage",), route="storage")
COMPONENTS["pi-analysis-runtime"]["deployment"] = dict(services=("analyze",), route="analyze")
COMPONENTS["pi-runtime-density"]["deployment"] = dict(services=("analyze", "web"), route="full")
COMPONENTS["pi-motion"]["deployment"] = dict(services=("motion",), route="motion")
COMPONENTS["pi-motion-unit"]["deployment"] = dict(services=("motion",), route="full")
COMPONENTS["pi-sensors"]["deployment"] = dict(services=("sensors",), route="sensors")
COMPONENTS["pi-oled"]["deployment"] = dict(services=("oled",), route="oled")
COMPONENTS["pi-thingspeak"]["deployment"] = dict(services=("thingspeak",), route="thingspeak")
for _name in ("pi-gps", "pi-enrichment"):
    COMPONENTS[_name]["deployment"] = dict(services=("acquire",), route="acquire")
COMPONENTS["pi-time-health"]["deployment"] = dict(
    services=("acquire", "analyze", "oled", "web", "thingspeak"), route="full")
del _definition, _name


# Fixed recovery scopes, also installed with the privileged backup helper. Scope
# names never expand to arbitrary client-supplied paths or application imports.
BACKUP_SCOPES = {
    "logbook": dict(root="data", path="logbook.sqlite3", kind="sqlite", allow_absent=True,
                    versions=(0, 1), tables=("logbook_events", "logbook_revisions", "logbook_runtime"),
                    optional_tables=("logbook_service_state",)),
    "configuration": dict(root="config", path="config.json", kind="json", allow_absent=False),
}
BACKUP_POLICIES = {
    "none": dict(max_age_seconds=None),
    "component": dict(max_age_seconds=3600),
    "full": dict(max_age_seconds=3600),
}
for _definition in COMPONENTS.values():
    _definition["backup"] = dict(policy="full", scopes=()) if _definition["deployment"]["services"] else dict(policy="none", scopes=())
for _name in ("pi-static", "logbook-ui", "pi-runtime-context", "pi-gps", "pi-enrichment"):
    COMPONENTS[_name]["backup"] = dict(policy="none", scopes=())
COMPONENTS["logbook"]["backup"] = dict(policy="component", scopes=("logbook",))
COMPONENTS["pi-thingspeak"]["backup"] = dict(policy="none", scopes=())
COMPONENTS["pi-oled"]["backup"] = dict(policy="none", scopes=())
COMPONENTS["pi-web"]["backup"] = dict(policy="component", scopes=("configuration", "logbook"))
del _definition, _name


def backup_requirements(components, *, route, force_full=False):
    """Union source owners' recovery data; test consumers never add backup work."""
    route_policy(route)
    scopes, reasons = set(), []
    policy = "full" if force_full or route == "full" else "none"
    if route != "none":
        for name in sorted(set(components)):
            rule = COMPONENTS.get(name, {}).get("backup")
            if (not isinstance(rule, dict) or rule.get("policy") not in BACKUP_POLICIES or
                    not isinstance(rule.get("scopes"), (tuple, list)) or
                    any(scope not in BACKUP_SCOPES for scope in rule["scopes"]) or
                    (rule["policy"] == "component") != bool(rule["scopes"])):
                policy = "full"
                reasons.append(f"Missing or invalid backup contract: {name}")
                continue
            reasons.append(f"{name}: {rule['policy']}")
            if rule["policy"] == "full":
                policy = "full"
            elif rule["policy"] == "component" and policy != "full":
                policy = "component"
                scopes.update(rule["scopes"])
    if route == "none":
        policy = "none"
    if policy != "component":
        scopes.clear()
    return dict(schema=1, policy=policy, scopes=sorted(scopes),
                max_age_seconds=BACKUP_POLICIES[policy]["max_age_seconds"], reasons=reasons)


def source_owners(path: str) -> list[str]:
    """Return exact source owners, or owners of the longest matching prefix.

    Test targets are validation consumers rather than source ownership claims.
    An empty result deliberately leaves conservative fallback to the caller.
    """
    exact = [name for name, definition in COMPONENTS.items() if path in definition["paths"]]
    if exact:
        return exact
    matches = [(len(prefix), name) for name, definition in COMPONENTS.items()
               for prefix in definition.get("prefixes", ()) if path.startswith(prefix)]
    if not matches:
        return []
    longest = max(length for length, _ in matches)
    owners = {name for length, name in matches if length == longest}
    return [name for name in COMPONENTS if name in owners]


def expand_components(components) -> list[str]:
    selected = set()
    visiting = set()

    def visit(name):
        if name not in COMPONENTS:
            raise ValueError(f"Unknown component: {name}")
        if name in visiting:
            raise ValueError(f"Component dependency cycle: {name}")
        if name in selected:
            return
        visiting.add(name)
        for dependency in COMPONENTS[name]["requires"]:
            visit(dependency)
        visiting.remove(name)
        selected.add(name)

    for name in components:
        visit(name)
    return [name for name in COMPONENTS if name in selected]
