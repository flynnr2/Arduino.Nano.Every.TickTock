import pathlib
import subprocess


def test_gnss_controller(tmp_path):
    root = pathlib.Path(__file__).resolve().parents[1]
    executable = tmp_path / "gnss_controller_test"
    subprocess.run(["c++", "-std=c++11", "-Wall", "-Wextra", "-I", str(root / "Nano.Every/src"),
                    str(root / "Nano.Every/src/GnssController.cpp"),
                    str(root / "tests/firmware/gnss_controller_test.cpp"), "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True)
