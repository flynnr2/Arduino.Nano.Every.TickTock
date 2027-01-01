import pathlib
import subprocess

import pytest


@pytest.mark.parametrize("diags", (0, 1))
@pytest.mark.parametrize("target", [-1, 1, 2, 3, 4, 6])
def test_gnss_controller(tmp_path, target, diags):
    root = pathlib.Path(__file__).resolve().parents[1]
    executable = tmp_path / "gnss_controller_test"
    subprocess.run(["c++", f"-DENABLE_GNSS_DIAGNOSTICS={diags}", "-std=c++11", "-Wall", "-Wextra", f"-DGNSS_TARGET={target}", "-I", str(root / "Nano.Every/src"),
                    str(root / "Nano.Every/src/GnssController.cpp"),
                    str(root / "tests/firmware/gnss_controller_test.cpp"), "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True)
