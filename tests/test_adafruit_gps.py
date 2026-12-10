from pathlib import Path
import subprocess


import pytest


@pytest.mark.parametrize("source", ("adafruit_gps_test", "adafruit_gps_baud_test"))
def test_adafruit_gps(tmp_path, source):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / source
    subprocess.run(["c++", "-std=c++11", "-Wall", "-Wextra", "-I", str(root / "Nano.Every/src"),
                    str(root / "Nano.Every/src/AdafruitGps.cpp"),
                    str(root / "tests/firmware" / f"{source}.cpp"), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
