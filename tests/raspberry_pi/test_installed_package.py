"""Smoke-test wheel installs with the Pi's offline, non-hardware dependencies."""
import csv
from importlib.metadata import distribution
import json
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
PI = ROOT / 'Raspberry.Pi'
RUNTIME_DEPENDENCIES = ('pyserial', 'waitress', 'Flask', 'blinker', 'click',
                        'itsdangerous', 'Jinja2', 'MarkupSafe', 'Werkzeug')
REPLAY = (
    'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=synthetic-smoke\n'
    'SCH,CSW,canonical_swing_v2,seq,edge0_tcb0,edge1_tcb0,edge2_tcb0,edge3_tcb0,edge4_tcb0,drop_ir,drop_pps,drop_swing\n'
    'SCH,CPS,canonical_pps_v1,seq,edge_tcb0,gps_status,holdover_age_ms,cap16,latency16,now32,drop_pps\n'
    'CSW,1,0,15600000,16000000,31600000,32000000,0,0,0\n'
    'CPS,1,16000000,2,0,9216,64,16000064,0\n'
)


def run(*args, cwd):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f'{args}:\n{result.stdout}{result.stderr}'
    return result.stdout


def copy_runtime_dependencies(site_packages):
    # Reuse host-installed files by distribution, including metadata for pip check.
    # A separate venv and an allowlist keep editable installs and scientific packages out.
    for name in RUNTIME_DEPENDENCIES:
        dependency = distribution(name)
        files = dependency.files
        assert files is not None, f'No installed file metadata for {name}'
        for file in files:
            if '..' in file.parts or file.suffix == '.pyc':
                continue
            destination = site_packages / file
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dependency.locate_file(file), destination)


def test_installed_pi_replays_and_serves_dashboard_without_scientific_stack(tmp_path):
    assert not tmp_path.resolve().is_relative_to(ROOT)
    pi_source = tmp_path / 'pi'
    shutil.copytree(PI / 'pendulum_pi', pi_source / 'pendulum_pi',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(PI / 'pyproject.toml', pi_source)
    runtime_source = tmp_path / 'runtime-source'
    run(sys.executable, '-I', PI / 'deploy/runtime_support.py', ROOT, runtime_source, cwd=tmp_path)

    wheelhouse = tmp_path / 'wheels'
    pip = ('-I', '-m', 'pip', '--isolated', '--disable-pip-version-check')
    run(sys.executable, *pip, 'wheel', '--no-index', '--no-deps', '--no-build-isolation',
        '--wheel-dir', wheelhouse, pi_source, runtime_source, cwd=tmp_path)

    environment = tmp_path / 'venv'
    run(sys.executable, '-I', '-m', 'venv', environment, cwd=tmp_path)
    python = environment / 'bin/python'
    site_packages = Path(run(python, '-I', '-c',
                             'import sysconfig; print(sysconfig.get_path("purelib"))',
                             cwd=tmp_path).strip())
    copy_runtime_dependencies(site_packages)
    run(python, *pip, 'install', '--no-index', '--no-deps',
        *sorted(wheelhouse.glob('*.whl')), cwd=tmp_path)
    run(python, *pip, 'check', cwd=tmp_path)

    cli = environment / 'bin/pendulum-pi'
    config = tmp_path / 'config.json'
    initialized = run(python, '-I', cli, 'init', '--config', config, cwd=tmp_path)
    settings = json.loads(config.read_text())
    token = settings['api_token']
    assert token and token not in initialized
    settings['min_free_mb'] = 0
    config.write_text(json.dumps(settings))
    checked = run(python, '-I', cli, 'check-config', '--config', config, cwd=tmp_path)
    assert 'api_token' not in json.loads(checked) and token not in checked

    wire = tmp_path / 'synthetic-wire.txt'
    wire.write_text(REPLAY)
    run(python, '-I', cli, 'replay', '--config', config, '--input', wire, '--pace', '0', cwd=tmp_path)
    status = json.loads((tmp_path / settings['runtime_dir'] / 'status.json').read_text())
    assert status['stopped']
    for name in ('PCSW.CSV', 'PCPS.CSV'):
        recorded, = (tmp_path / settings['data_dir']).glob(f'*/segment-*/{name}')
        with recorded.open() as log:
            assert [row['seq'] for row in csv.DictReader(log)] == ['1']

    run(python, '-I', '-c', '''
import importlib.util
from pathlib import Path
import sys

import pendulum_analysis.air_density as density
import pendulum_analysis.operator_context as context
import pendulum_pi.web as web

site_packages = Path(sys.argv[1]).resolve()
for module in (density, context, web):
    assert Path(module.__file__).resolve().is_relative_to(site_packages), module.__file__
for name in ('numpy', 'scipy', 'pandas', 'matplotlib', 'obspy', 'pendulum_analysis.cli'):
    assert importlib.util.find_spec(name) is None, name
with web.create_app(sys.argv[2]).test_client() as client:
    index = client.get('/')
    assert index.status_code == 200 and b'/static/app.js' in index.data
    script = client.get('/static/app.js')
    assert script.status_code == 200 and script.data
''', site_packages, config, cwd=tmp_path)
