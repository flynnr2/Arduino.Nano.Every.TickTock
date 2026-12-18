import csv
import json

import pytest

from tools.derive_pps_utc import derive


@pytest.mark.parametrize("compact", [False, True], ids=["verbose", "compact"])
def test_estimates_respect_wire_order_conflicts_resets_and_pi_commits(tmp_path, compact):
    def capture(seq, tick):
        if compact:
            return f"CPS,{seq},{tick},2,0,0\n".encode()
        return f"CPS,{seq},{tick},2,0,0,0,{tick},0\n".encode()

    def estimate(seq, tick, second):
        return f"STS,PROGRESS_UPDATE,PPS_UTC_EST,1,{seq},{tick},{second}\n".encode()

    # Same-epoch copies must agree. An earlier estimate cannot label a later
    # capture. Existing RMC labels survive, and a key reused across boots is
    # ambiguous even when the duplicate CPS was filtered out of PCPS.
    reset_cause = b"STS,PROGRESS_UPDATE,rstfr,boot_seq=2\n"
    wire = [
        reset_cause,
        capture(1, 10), estimate(1, 10, 1), estimate(1, 10, 2),
        estimate(2, 20, 3), capture(2, 20),
        capture(3, 30), estimate(3, 30, 4),
        capture(4, 40), estimate(4, 40, 5),
        capture(5, 50), reset_cause, estimate(5, 50, 6), estimate(5, 50, 6),
        b"STS,PROGRESS_UPDATE,Begin setup() ...\n", capture(4, 40),
        capture(6, 60), capture(7, 70),
        estimate(7, 70, 7).replace(b",1,7,", b",2,7,"),
    ]
    raw = tmp_path / "RAW.jsonl"
    entries = [dict(fragment=False, raw_hex=line.hex()) for line in wire]
    entries.append(dict(fragment=True, raw_hex=estimate(7, 70, 7).hex()))
    committed_raw = "".join(json.dumps(entry) + "\n" for entry in entries).encode()
    raw.write_bytes(committed_raw + (json.dumps(dict(fragment=False,
        raw_hex=estimate(6, 60, 7).hex())) + "\n").encode())
    pcps = tmp_path / "PCPS.CSV"
    committed_pcps = (
        b"seq,edge_tick,pps_utc,pps_utc_source\n"
        b"1,10,,\n2,20,,\n3,30,2000-01-01T00:00:03Z,nmea_rmc\n4,40,,\n5,50,,\n6,60,,\n7,70,,\n"
    )
    pcps.write_bytes(committed_pcps + b"8,80,,\n")
    (tmp_path / "manifest.json").write_text(json.dumps(dict(committed_bytes={
        raw.name: len(committed_raw), pcps.name: len(committed_pcps)})))
    output = tmp_path / "derived.csv"
    assert derive(tmp_path, output) == 1
    with output.open(newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows[1:] == [
        ["1", "10", "", ""],
        ["2", "20", "", ""],
        ["3", "30", "2000-01-01T00:00:03Z", "nmea_rmc"],
        ["4", "40", "", ""],
        ["5", "50", "2000-01-01T00:00:06Z", "pps_count"],
        ["6", "60", "", ""],
        ["7", "70", "", ""],
    ]
