"""The slim live distribution must cover shared imports without scientific deps."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'Raspberry.Pi/deploy/runtime_support.py'
spec = importlib.util.spec_from_file_location('runtime_support', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_real_runtime_imports_are_covered_and_shared_bytes_are_unchanged(tmp_path):
    destination = tmp_path / 'runtime'
    module.stage(ROOT, destination)
    package = destination / 'pendulum_analysis'
    assert sorted(path.name for path in package.iterdir()) == ['air_density.py', 'operator_context.py']
    assert not (package / '__init__.py').exists()
    for path in package.iterdir():
        assert path.read_bytes() == (ROOT / 'pendulum_analysis' / path.name).read_bytes()


@pytest.fixture
def source(tmp_path):
    (tmp_path / 'pendulum_analysis').mkdir()
    for name in module.MODULES:
        (tmp_path / 'pendulum_analysis' / (name + '.py')).write_text('import math\n')
    (tmp_path / 'Raspberry.Pi/pendulum_pi').mkdir(parents=True)
    return tmp_path


def test_new_live_analysis_dependency_requires_explicit_packaging(source):
    (source / 'Raspberry.Pi/pendulum_pi/web.py').write_text('from pendulum_analysis.new_feature import use\n')
    with pytest.raises(ValueError, match='Unpackaged live analysis import'):
        module.validate_source(source)


def test_shared_runtime_dependency_cannot_silently_gain_numpy(source):
    (source / 'pendulum_analysis/operator_context.py').write_text('def load():\n    import numpy\n')
    with pytest.raises(ValueError, match='non-stdlib dependency'):
        module.validate_source(source)


def test_relative_dependency_requires_explicit_packaging(source):
    (source / 'pendulum_analysis/operator_context.py').write_text('from .helper import load\n')
    with pytest.raises(ValueError, match='unstaged relative import'):
        module.validate_source(source)
