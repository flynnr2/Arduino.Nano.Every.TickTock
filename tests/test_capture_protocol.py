"""Exercise firmware capture assembly and its complete host wire contract."""
import csv
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from firmware_helpers import extract_function

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


logger = module("capture_test_logger", "tools/nano_capture.py")


def compile_test(tmp_path, filename, sources=(), defines=()):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text("#pragma once\n#include <stdint.h>\n")
    (tmp_path / "util").mkdir(exist_ok=True)
    (tmp_path / "util/atomic.h").write_text(
        "#pragma once\n#define ATOMIC_RESTORESTATE 0\n"
        "#define ATOMIC_BLOCK(x) for (bool once = true; once; once = false)\n")
    binary = tmp_path / filename
    subprocess.run([compiler, "-std=c++11", "-O2", "-Werror=format", "-DF_CPU=16000000UL", *defines,
                    "-I", str(tmp_path), "-I", str(SRC),
                    str(ROOT / "tests/firmware" / (filename + ".cpp")),
                    *(str(SRC / s) for s in sources), "-o", str(binary)], check=True)
    return subprocess.run([str(binary)], check=True, text=True, capture_output=True).stdout


def test_python_capture_schemas_match_shared_header():
    header = (SRC / "PendulumProtocol.h").read_text()
    for family, fields in (("SWING", logger.CSW_FIELDS), ("PPS", logger.CPS_FIELDS)):
        declared = re.search(rf'CANONICAL_{family}_SCHEMA\[\] PROGMEM =\s*"([^"]+)"', header)[1]
        assert declared.split(",") == fields
    assert logger.PROTOCOL_VERSION == re.search(r"PROTOCOL_VERSION = (\d+)", header)[1]
    assert logger.CANONICAL_SWING_SCHEMA_ID == re.search(r'CANONICAL_SWING_SCHEMA_ID\[\] = "([^"]+)"', header)[1]
    assert logger.CANONICAL_PPS_SCHEMA_ID == re.search(r'CANONICAL_PPS_SCHEMA_ID\[\] = "([^"]+)"', header)[1]


@pytest.mark.parametrize("options,fw_version,window,pps_schema", [
    pytest.param((), "0.0.0-dev", (40, 850), "canonical_pps_v2", id="default"),
    pytest.param(('-DFW_VERSION="long-' + "x" * 400 + '"',),
                 "long-" + "x" * 400, (40, 850), "canonical_pps_v2", id="oversized"),
    pytest.param(("-DPPS_UTC_MIN_MS=50", "-DPPS_UTC_MAX_MS=800"),
                 "0.0.0-dev", (50, 800), "canonical_pps_v2", id="measured-window"),
    pytest.param(("-DENABLE_GNSS_CONTROL=0",), "0.0.0-dev", None, "canonical_pps_v2", id="pps-only-target"),
    pytest.param(("-DENABLE_TCB_LATENCY_TRACE_ALL=1",), "0.0.0-dev", (40, 850),
                 "canonical_pps_v1", id="every-event"),
    pytest.param(("-DENABLE_TCB_LATENCY_DIAG=0", "-DENABLE_TCB_LATENCY_TRACE_ALL=0"),
                 "0.0.0-dev", (40, 850), "canonical_pps_v2", id="capture-only"),
])
def test_firmware_serialization_round_trips_through_host(tmp_path, options, fw_version, window, pps_schema):
    serial = (SRC / "SerialParser.cpp").read_text()
    status = (SRC / "StatusTelemetry.cpp").read_text()
    helpers = serial[serial.index("bool appendCommaU32("):serial.index("constexpr uint32_t TX_TAIL_BUDGET")]
    functions = [extract_function(serial, f) for f in (
        "static bool sendStatusFromOwnedBufferImpl(", "void sendStatusFromOwnedBuffer(",
        "void printCsvHeader()", "bool sendCanonicalPeriodSample(", "bool sendCanonicalPpsSample(")]
    functions += [extract_function(status, f) for f in (
        "char* prepareStatusLineBuf()", "void releaseStatusLineBuf()", "int __attribute__((noinline)) formatSampleConfig(",
        "void emitSchemaHeader()", "void emitStatusSampleConfig()", "const char* eepromSlotCodeToStr(",
        "void emitEepromLoadStatus()")]
    (tmp_path / "capture_wire_under_test.inc").write_text(helpers + "\n" + "\n".join(functions))
    wire = compile_test(tmp_path, "capture_wire_test", defines=options)
    config_fields = ("pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,"
                     f"cps={pps_schema},fw={fw_version}")
    if window is not None:
        config_fields += f",pps_utc=rmc_v1,pps_utc_min_ms={window[0]},pps_utc_max_ms={window[1]}"
    payload_limit = 384 - 32 - 1  # CSV_PAYLOAD_MAX less its terminator
    expected_cfg_status = "STS,PROGRESS_UPDATE," + ("cfg," + config_fields)[:payload_limit]
    expected_cfg = "CFG," + config_fields[:payload_limit]
    assert wire.splitlines()[:5] == [
        f"STS,PROGRESS_UPDATE,schema,sts=5,eeprom=7,css=canonical_swing_v2,cps={pps_schema}",
        expected_cfg_status,
        expected_cfg,
        "STS,PROGRESS_UPDATE,eep,src=A,a=ok,b=crc,seq=4294967295,sch=7,loaded=6,migrate=1,protected=0,pps_hz=16000005,pps_slots=3",
        "STS,PROGRESS_UPDATE,eep,src=D,a=mag,b=ncm,seq=-,sch=7,loaded=0,migrate=0,protected=1,pps_hz=0,pps_slots=0",
    ]
    compact = pps_schema == "canonical_pps_v2"
    if compact:
        assert "SCH,CPS,canonical_pps_v2,seq,edge_tcb0,gps_status,holdover_age_ms,drop_pps" in wire.splitlines()
        assert "CPS,4294967295,4294967195,3,4294967295,4294967295" in wire.splitlines()
        wire += "STS,PROGRESS_UPDATE,PPS_UTC,1,4294967295,4294967195,0\n"
    out = tmp_path / "capture"
    with logger.Capture(out) as capture:
        capture.feed(wire.encode())
        assert capture.malformed == 0
        assert capture.ready
    files = {p.name for p in out.iterdir()}
    assert set(files) == {"PCSW.CSV", "PCPS.CSV", "CFG.CSV", "HDR.CSV", "STS.CSV", "wire_raw.log", "manifest.json"}
    with (out / "PCSW.CSV").open() as stream:
        row = list(csv.DictReader(stream))[0]
    assert row["seq"] == str(2**32 - 1)
    assert row["edge2_tick"] == "0"
    assert row["drop_swing"] == str(2**32 - 1)
    assert len(row) == 13
    assert set(("adj_diag", "adj_comp_diag", "drop_pps")).isdisjoint(row)
    assert all(row[field] == "" for field in logger.ENV_FIELDS)
    with (out / "PCPS.CSV").open() as stream:
        row = list(csv.DictReader(stream))[0]
    assert row["edge_tick"] == str(2**32 - 101)
    assert row["cap16"] == ("" if compact else str(2**16 - 1))
    assert row["latency16"] == ("" if compact else str(2**16 - 1))
    assert row["now32"] == ("" if compact else str(2**32 - 1))
    assert len(row) == 15
    # Only associate the injected label when CFG actually advertised pairing.
    paired = compact and "pps_utc=rmc_v1" in expected_cfg
    assert row["pps_utc"] == ("2000-01-01T00:00:00Z" if paired else "")
    assert row["pps_utc_source"] == ("nmea_rmc" if paired else "")
    assert all(row[field] == "" for field in logger.ENV_FIELDS)


@pytest.mark.parametrize("buffer_diagnostics", [0, 1])
def test_swing_capture_wrap_overlap_and_backpressure(tmp_path, buffer_diagnostics):
    compile_test(tmp_path, "swing_capture_test", ("PeriodAssembler.cpp",),
                 (f"-DENABLE_BUFFER_DIAGNOSTICS={buffer_diagnostics}",))



def test_strict_fixture_oracle(tmp_path):
    """Production capture tolerates bad rows; regression fixtures must remain clean."""
    fixtures = ROOT / "tests/fixtures/nano_capture"
    with logger.Capture(tmp_path / "valid") as capture:
        capture.feed((fixtures / "valid_canonical_serial.txt").read_bytes())
        assert capture.ready and capture.malformed == capture.before_ready == 0
        assert capture.counts["CSW"] == capture.counts["CPS"] == 1
    with logger.Capture(tmp_path / "malformed") as capture:
        capture.feed((fixtures / "malformed_row_serial.txt").read_bytes())
        assert capture.malformed > 0
    with logger.Capture(tmp_path / "conflict") as capture:
        with pytest.raises(logger.CaptureError):
            capture.feed((fixtures / "conflicting_schema_serial.txt").read_bytes())
