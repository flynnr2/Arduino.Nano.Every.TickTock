"""An old update command must never mutate a verified release in place."""
from pathlib import Path
import subprocess


def test_retired_updater_refuses_before_mutating():
    script = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/update-dashboard.sh'
    result = subprocess.run(['bash', str(script), '--revision', 'anything'], capture_output=True, text=True)
    assert result.returncode == 2
    assert 'retired' in result.stderr
    assert 'No files or services have been changed' in result.stderr
