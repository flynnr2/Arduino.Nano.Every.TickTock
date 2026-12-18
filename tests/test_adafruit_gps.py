from pathlib import Path
import subprocess


import pytest


@pytest.mark.parametrize("diags", (0, 1))
@pytest.mark.parametrize("source", ("adafruit_gps_test", "adafruit_gps_baud_test"))
def test_adafruit_gps(tmp_path, source, diags):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / source
    subprocess.run(["c++", f"-DENABLE_GNSS_DIAGNOSTICS={diags}", "-std=c++11", "-Wall", "-Wextra", "-I", str(root / "Nano.Every/src"),
                    str(root / "Nano.Every/src/AdafruitGps.cpp"),
                    str(root / "Nano.Every/src/RmcReceiver.cpp"),
                    str(root / "tests/firmware" / f"{source}.cpp"), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_rmc_receiver_without_pmtk(tmp_path):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "rmc_receiver_test"
    subprocess.run(["c++", "-std=c++11", "-Wall", "-Wextra", "-DGNSS_TARGET=1",
                    "-I", str(root / "Nano.Every/src"),
                    str(root / "Nano.Every/src/RmcReceiver.cpp"),
                    str(root / "tests/firmware/rmc_receiver_test.cpp"),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
