"""HTTP integration tests, including bounded live-file snapshots."""
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import time

import pytest

from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings, load_settings, save_settings
from pendulum_pi.web import create_app

TOKEN = "test-token-for-local-administration"


@pytest.fixture
def setup(tmp_path):
    config = tmp_path / "config.json"
    settings = Settings(data_dir=tmp_path / "data", runtime_dir=tmp_path / "runtime", api_token=TOKEN)
    settings.data_dir.mkdir()
    settings.runtime_dir.mkdir()
    save_settings(config, settings)
    app = create_app(config)
    app.testing = True
    return app.test_client(), config, settings


def headers(**kwargs):
    return {"Authorization": "Bearer " + TOKEN, **kwargs}


def test_status_flags_missing_stale_and_fresh(setup):
    client, _, settings = setup
    assert client.get("/api/status").json["service_stale"]
    state = {"updated_monotonic": time.monotonic(), "connected": True, "ready": True, "capture_stale": False, "logging": {"active": True, "error": None},
             "nano_tunables": {"fresh": True, "complete": True, "state": "ready", "values": {"ppsFastShift": 3}}}
    atomic_json(settings.runtime_dir / "status.json", state)
    assert client.get("/api/status").json["healthy"]
    assert client.get('/api/status').json['nano_tunables']['fresh']
    state["updated_monotonic"] -= 6
    atomic_json(settings.runtime_dir / "status.json", state)
    assert not client.get("/api/status").json["healthy"]
    assert not client.get('/api/status').json['nano_tunables']['fresh']
    state["updated_monotonic"] = time.monotonic() + 100
    atomic_json(settings.runtime_dir / "status.json", state)
    assert client.get("/api/status").json["service_stale"]


def test_configuration_protected_validated_and_redacted(setup):
    client, config, settings = setup
    response = client.get("/api/config")
    assert "api_token" not in response.json["settings"]
    assert TOKEN not in response.text
    assert client.post("/api/config", json={"logging_enabled": False}).status_code == 401
    assert client.post("/api/config", json={"logging_enabled": False}, headers=headers(Origin="https://elsewhere.example")).status_code == 403
    assert client.post("/api/config", json={"logging_enabled": False}, headers=headers(**{"Sec-Fetch-Site": "cross-site"})).status_code == 403
    for invalid in ({"logging_enabled": "false"}, {"segment_bytes": 1}, {"serial_port": "/dev/elsewhere"}, {"flush_seconds": True}, {"short_minutes": 31}, [], {}):
        assert client.post("/api/config", json=invalid, headers=headers()).status_code == 400
    assert client.post("/api/config", json={"logging_enabled": False}, headers=headers(Origin="http://localhost")).status_code == 200
    assert not load_settings(config).logging_enabled
    save_settings(config, replace(settings, api_token=""))
    assert client.post("/api/config", json={"logging_enabled": True}, headers=headers()).status_code == 403


def test_observatory_settings_and_bounded_history_api(setup):
    client, config, _ = setup
    assert client.get('/api/config').json['settings']['target_period_s'] is None
    assert client.post('/api/config', json={'target_period_s': 2}, headers=headers()).status_code == 200
    assert load_settings(config).target_period_s == 2
    for patch in ({'target_period_s': 0}, {'target_period_s': True}, {'history_max_mb': 0},
                  {'history_retention_days': 0}):
        assert client.post('/api/config', json=patch, headers=headers()).status_code == 400
    assert client.post('/api/config', json={'target_period_s': None}, headers=headers()).status_code == 200
    result = client.get('/api/history')
    assert result.status_code == 200
    assert result.json['points'] == []
    for query in ('start=nan', 'end=inf', 'start=-1', 'start=5&end=4',
                  'start=0&end=999999999', 'max_points=99999999', 'max_points=1',
                  'session=../../private', 'unknown=true', 'series=unknown'):
        assert client.get('/api/history?' + query).status_code == 400


def test_optical_geometry_can_be_set_and_cleared_without_overwriting_other_fields(setup):
    client, config, _ = setup
    original = config.read_bytes()
    assert client.post('/api/config', json={'optical_path_mm': 5.2}, headers=headers()).status_code == 200
    for bad in (True, '5.2', -1, float('inf'), 10**400):
        assert client.post('/api/config', json={'pivot_to_beam_mm': bad}, headers=headers()).status_code == 400
    assert client.post('/api/config', json={'pivot_to_beam_mm': 248.5}, headers=headers()).status_code == 200
    current = client.get('/api/config').json['settings']
    assert (current['optical_path_mm'], current['pivot_to_beam_mm']) == (5.2, 248.5)
    assert client.post('/api/config', json={'optical_path_mm': 7, 'target_period_s': 2},
                       headers=headers()).status_code == 400
    assert client.post('/api/config', json={'optical_path_mm': None, 'pivot_to_beam_mm': None},
                       headers=headers()).status_code == 200
    assert client.get('/api/config').json['settings']['optical_path_mm'] is None
    assert config.read_bytes() == original


def test_time_health_cannot_remain_fresh_when_acquisition_stops(setup):
    client, _, settings = setup
    atomic_json(settings.runtime_dir / 'status.json', {
        'updated_monotonic': time.monotonic() - 10,
        'time_health': {'status': 'synchronized', 'source': 'NTP', 'fresh': True},
        'gps_health': {'status': 'available', 'fresh': True, 'fix_mode': 3,
                       'satellites_used': 7, 'satellites_visible': 9}})
    response = client.get('/api/status').json
    health = response['time_health']
    assert not health['fresh']
    assert health['status'] == 'unavailable'
    assert response['gps_health']['status'] == 'unavailable'
    assert response['gps_health']['fix_mode'] is None
    assert response['gps_health']['satellites_used'] is None


@pytest.mark.parametrize('route', [
    '/api/earthquakes', '/api/earthquakes/private', '/api/earthquakes/lookup',
    '/api/earthquakes/config', '/api/phase', '/api/history/environment', '/api/history/temperature'])
def test_removed_online_analysis_routes_are_absent(setup, route):
    client, _, settings = setup
    assert client.get(route).status_code == 404
    assert client.post(route, json={}, headers=headers()).status_code == 404
    assert not (settings.runtime_dir/'response-history').exists()


def test_command_validation_enqueue_and_timeout(setup):
    client, _, settings = setup
    for command in ("reset defaults", "get X\nreset defaults", "get X\r", "set X nan", "set X -1", "set X +1", "set X 1.5", "set X 4294967296", "set X 1;reset", "emit anything"):
        assert client.post("/api/commands", json={"command": command}, headers=headers()).status_code == 400
    response = client.post("/api/commands", json={"command": "get ppsFastShift"}, headers=headers())
    assert response.status_code == 202
    ident = response.json["id"]
    assert (settings.runtime_dir / "commands" / f"{ident}.json").exists()
    assert client.get(f"/api/commands/{ident}").json["state"] == "queued"
    atomic_json(settings.runtime_dir / "results" / f"{ident}.json", {"id": ident, "state": "sent", "updated_monotonic": time.monotonic() - 31})
    assert client.get(f"/api/commands/{ident}").json["state"] == "timeout"
    assert client.get("/api/commands/bogus").status_code == 404
    for index in range(32):
        atomic_json(settings.runtime_dir / "commands" / f"{index:032x}.json", {})
    assert client.post("/api/commands", json={"command": "emit meta"}, headers=headers()).status_code == 429


def test_nano_reads_need_no_token_but_changes_still_do(setup):
    client, config, settings = setup
    from pendulum_pi.commands import NANO_TUNABLES
    from pendulum_pi.config import HOT_FIELDS, settings_to_dict
    data = client.get('/api/config').json
    assert set(data['settings']) == set(settings_to_dict(settings, redact=True))
    assert set(data['editable']) == HOT_FIELDS
    assert data['nano_parameters'] == NANO_TUNABLES
    assert client.post('/api/commands', json={'command': 'get ppsMetrologyGraceMs'}).status_code == 202
    assert client.post('/api/commands', json={'command': 'set ppsMetrologyGraceMs 120000'},
                       headers=headers()).status_code == 400
    for token in (TOKEN, ''):
        save_settings(config, replace(settings, api_token=token))
        assert client.post('/api/commands', json={'command': 'get ppsFastShift'}).status_code == 202
        for command in ('set ppsFastShift 3', 'emit startup', 'repair eeprom', 'get unknownKey'):
            assert client.post('/api/commands', json={'command': command}).status_code == (401 if token else 403)
        for origin in ({'Origin': 'https://elsewhere.example'}, {'Sec-Fetch-Site': 'cross-site'}):
            assert client.post('/api/commands', json={'command': 'get ppsFastShift'}, headers=origin).status_code == 403
    assert client.post('/api/commands', json={'command': 'get ppsFastShift\nset ppsFastShift 4'}).status_code == 400


def test_file_listing_paginated_and_confined(setup, tmp_path):
    client, _, settings = setup
    for index in range(7):
        folder = settings.data_dir / f"session-{index}"
        folder.mkdir()
        (folder / "PCSW.CSV").write_text("header\nrecord\n")
    (settings.data_dir / "secret.txt").write_text("secret")
    (settings.data_dir / "session-link").symlink_to(tmp_path, target_is_directory=True)
    first = client.get("/api/files?limit=3").json
    assert len(first["entries"]) == 3
    second = client.get(f'/api/files?limit=3&cursor={first["next_cursor"]}').json
    assert len(second["entries"]) == 3
    assert not {item["path"] for item in first["entries"]} & {item["path"] for item in second["entries"]}
    assert len(client.get("/api/files").json["entries"]) == 7
    for path in ("../", "session-link", "/tmp", "session-0/../../"):
        assert client.get("/api/files", query_string={"path": path}).status_code == 404
    assert client.get("/api/download/secret.txt").status_code == 404
    (settings.data_dir / "PI.CSV").symlink_to(tmp_path / "config.json")
    assert client.get("/api/download/PI.CSV").status_code == 404
    assert client.get("/api/download/session-link/config.json").status_code == 404


def test_file_listing_explains_contents_and_segment_coverage(setup):
    client, _, settings = setup
    folder = settings.data_dir / 'synthetic-session' / 'segment-000001'
    folder.mkdir(parents=True)
    (folder / 'PCSW.CSV').write_text('synthetic header\n')
    atomic_json(folder / 'manifest.json', {'started_utc': '2026-11-10T12:00:00Z', 'closed_utc': '2026-11-10T13:00:00Z'})
    entries = client.get('/api/files?path=synthetic-session/segment-000001').json['entries']
    swing = next(entry for entry in entries if entry['name'] == 'PCSW.CSV')
    assert swing['label'] == 'Pendulum periods'
    assert swing['recording_start_utc'] == '2026-11-10T12:00:00Z'
    assert swing['recording_end_utc'] == '2026-11-10T13:00:00Z'
    assert swing['coverage_scope'] == 'segment'


def test_download_snapshot_excludes_partial_tail_and_concurrent_append(setup):
    client, _, settings = setup
    folder = settings.data_dir / "session-1" / "segment-000001"
    folder.mkdir(parents=True)
    path = folder / "PCSW.CSV"
    original = b"header\n" + b"record\n" * 20000
    path.write_bytes(original + b"unfinished" * 8000)
    response = client.get("/api/download/session-1/segment-000001/PCSW.CSV", buffered=False)
    with path.open("ab") as writer:
        writer.write(b" completed\nnew record\n")
    received = b"".join(response.response)
    assert received == original
    assert int(response.headers["Content-Length"]) == len(original)
    response.close()
    assert client.get("/api/download/session-1/segment-000001/PCSW.CSV").data.endswith(b"new record\n")


def test_download_concurrency_does_not_block_status_and_releases_on_close(setup):
    client, _, settings = setup
    (settings.data_dir / "PCSW.CSV").write_bytes(b"record\n" * 20000)
    first = client.get("/api/download/PCSW.CSV", buffered=False)
    second = client.get("/api/download/PCSW.CSV", buffered=False)
    assert client.get("/api/download/PCSW.CSV").status_code == 429
    assert client.get("/api/status").status_code == 200
    first.close()
    third = client.get("/api/download/PCSW.CSV", buffered=False)
    assert third.status_code == 200
    second.close()
    third.close()


def test_static_dashboard_has_local_assets_and_security_headers(setup):
    client, _, _ = setup
    response = client.get("/")
    assert response.status_code == 200
    assert 'src="/static/app.js"' in response.text
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/correlation.js").status_code == 404
    assert client.get("/static/app.css").status_code == 200


@pytest.mark.parametrize("change,healthy", [
    ({"capture_stale": True}, False),
    ({"capture_state": "processing_backlog"}, False),
    ({"capture_stale": False}, True),
    ({"config_error": "invalid configuration"}, False),
    ({"stopped": True}, False),
    ({"connected": False}, False),
    ({"ready": False}, False),
    ({"logging": {"enabled": True, "active": False, "error": None}}, False),
    ({"logging": {"enabled": False, "active": False, "error": None}}, True),
    ({"logging": {"enabled": True, "active": True, "error": "storage full"}}, False),
])
def test_health_reflects_capture_configuration_and_expected_recording(setup, change, healthy):
    client, _, settings = setup
    state = {"updated_monotonic": time.monotonic(), "source": "serial", "connected": True,
             "ready": True, "capture_stale": False, "config_error": None,
             "logging": {"enabled": True, "active": True, "error": None}}
    state.update(change)
    atomic_json(settings.runtime_dir / "status.json", state)
    assert client.get("/api/status").json["healthy"] is healthy


@pytest.mark.parametrize("source", ["serial", "demo", "replay"])
def test_status_retains_acquisition_source_for_dashboard_banner(setup, source):
    client, _, settings = setup
    atomic_json(settings.runtime_dir / "status.json", {"source": source, "updated_monotonic": time.monotonic()})
    assert client.get("/api/status").json["source"] == source


@pytest.mark.parametrize("command", ["set ppsFastShift 0", "set ppsFastShift 4294967295", "get ppsFastShift", "emit startup", "repair eeprom"])
def test_unsigned_command_forms_use_shared_validator(setup, command):
    client, _, _ = setup
    assert client.post("/api/commands", json={"command": command}, headers=headers()).status_code == 202


def test_detailed_response_is_offline_only_and_preserved_artifacts_are_untouched(setup, monkeypatch):
    client, _, settings = setup
    def unexpected(*args, **kwargs):
        pytest.fail('online response calculation was called')
    monkeypatch.setattr('pendulum_pi.response_history.calculate', unexpected)
    old_result = settings.data_dir.parent / 'prepared-response' / 'preserved.json'
    old_result.parent.mkdir()
    old_result.write_bytes(b'{"synthetic": "preserved offline result"}')
    original = old_result.read_bytes()
    for query in ('', '?start=100&end=200', '?start=nan&end=3'):
        assert client.get('/api/response' + query).status_code == 404
    assert not (settings.runtime_dir/'response-history').exists()
    assert old_result.read_bytes() == original


def test_dashboard_tabs_supported_controls_and_removed_assets(setup):
    from html.parser import HTMLParser
    import re
    client, _, _ = setup
    html = client.get('/').text
    class Elements(HTMLParser):
        def __init__(self):
            super().__init__(); self.elements=[]
        def handle_starttag(self, tag, attrs):
            self.elements.append((tag, dict(attrs)))
    parsed=Elements(); parsed.feed(html)
    ids=[a['id'] for _,a in parsed.elements if 'id' in a]
    assert len(ids)==len(set(ids))
    tabs=[a for _,a in parsed.elements if a.get('role')=='tab']
    assert [a['data-view'] for a in tabs]==['overview','history','cycle','configuration','data','health']
    assert [a['aria-selected'] for a in tabs]==['true','false','false','false','false','false']
    assert {a['aria-controls'] for a in tabs} <= set(ids)
    assert all(client.get(a['src']).status_code==200 for tag,a in parsed.elements if tag=='script')
    assert not any(name in html for name in ('earthquake-watch','swing-phase','motion-cycle-chart','environmental-relationships'))
    for asset in ('earthquakes.js','phase.js','correlation.js','forecast.js','raspberryshake.svg','response.js'):
        assert client.get('/static/'+asset).status_code==404
    source=Path(__file__).resolve().parents[2]/'Nano.Every/src/PendulumCommands.h'
    params=re.findall(r'PARAM_[A-Z_]+\[\] = "([^"]+)"',source.read_text())
    select=re.search(r'<select id="parameter"[^>]*>(.*?)</select>', html).group(1)
    assert re.findall(r'<option value="([^"]*)"', select)==['']
    assert set(client.get('/api/config').json['nano_parameters'])==set(params)
    assert 'id="token" type="password"' in html
    # Keep the Pi services inventory visible and other panels collapsed.
    class Disclosures(HTMLParser):
        def __init__(self):
            super().__init__(); self.stack=[]; self.view=None; self.panels=[]; self.summaries=[]
        def handle_starttag(self, tag, attrs):
            attrs=dict(attrs)
            if tag == 'section' and attrs.get('id', '').startswith('view-'):
                self.view=attrs['id']
            if self.view in {'view-health', 'view-data'}:
                assert not (tag == 'details' and 'open' in attrs)
                if 'panel' in attrs.get('class', '').split():
                    self.panels.append((tag,attrs))
    disclosure=Disclosures(); disclosure.feed(html)
    assert len(disclosure.panels) == 9
    sections = [(tag, attrs) for tag, attrs in disclosure.panels if tag != 'details']
    assert len(sections) == 1
    assert sections[0][0] == 'section'
    assert sections[0][1].get('aria-labelledby') == 'service-inventory-heading'
    health=html.split('id="panel-time-reference-health"')[1]
    for title in ('Pi UTC reference', 'GPS receiver', 'Nano PPS calibration', 'GPS, NMEA and PPS reference details'):
        assert f'<details><summary>{title}</summary>' in health
    assert html.index('id="cycle-half-period-chart"') < html.index('id="cycle-velocity-chart"')
    assert 'previous formula' not in html


def test_backup_status_reports_recorded_verification_only(setup):
    client, config, _ = setup
    assert client.get('/api/status').json['backup']['state']=='unknown'
    status={'state':'verified','message':'Manifest checked; restore not yet tested','verified_utc':'2026-11-08T12:00:00Z'}
    atomic_json(config.parent/'backup-status.json',status)
    assert client.get('/api/status').json['backup']==status
    (config.parent/'backup-status.json').write_text('x'*65537)
    assert client.get('/api/status').json['backup']['state']=='unknown'
    status_path=config.parent/'backup-status.json'; status_path.unlink()
    target=config.parent/'external-status.json'; atomic_json(target,status)
    status_path.symlink_to(target)
    assert client.get('/api/status').json['backup']['state']=='unknown'


def test_operator_annotations_are_bounded_read_only_context(setup, monkeypatch):
    client, config, _ = setup
    point={'time':150,'segment':'one','boundary':[],'window_period_s':2.0}
    monkeypatch.setattr('pendulum_pi.web.query_history',lambda *a,**k:dict(points=[point]))
    context={'schema':'pendulum-operator-context.v1','events':[
        {'receipt_utc':'1970-01-01T00:02:30Z','event':'Approximate mechanical adjustment','approximate':True},
        {'receipt_utc':'1970-01-01T00:05:00Z','event':'Later observation','approximate':False}]}
    atomic_json(config.parent/'operator-context.json',context)
    data=client.get('/api/history?start=100&end=200').json
    assert data['points']==[point]  # Context never becomes a capture boundary.
    assert data['operator_context']['events']==context['events'][:1]
    assert client.post('/api/history',json=context,headers=headers()).status_code==405
    (config.parent/'operator-context.json').write_text('{bad')
    assert client.get('/api/history?start=100&end=200').json['points']==[point]


@pytest.mark.parametrize('route', ['/api/config', '/api/commands'])
def test_separate_web_workers_serialize_mutations(setup, monkeypatch, route):
    import threading
    from pendulum_pi import web

    client, config, settings = setup
    second_app = create_app(config)
    second_app.testing = True
    second_client = second_app.test_client()
    if route == '/api/config':
        payloads = ({'flush_seconds': 3}, {'segment_seconds': 600})
        function = 'save_settings'
    else:
        payloads = ({'command': 'get ppsFastShift'}, {'command': 'get ppsSlowShift'})
        function = 'atomic_json'
        queue = settings.runtime_dir/'commands'
        queue.mkdir()
        for index in range(31):
            atomic_json(queue/f'{index:032x}.json', {'id': f'{index:032x}'})

    first_writing, second_lock_attempt, release = (threading.Event() for _ in range(3))
    original_write = getattr(web, function)
    original_flock = web.fcntl.flock
    responses, errors = {}, []

    def write(*args, **kwargs):
        if threading.current_thread().name == 'first-web-worker' and not first_writing.is_set():
            first_writing.set()
            if not release.wait(5):
                raise RuntimeError('test did not release first worker')
        return original_write(*args, **kwargs)

    def flock(fd, operation):
        if threading.current_thread().name == 'second-web-worker':
            second_lock_attempt.set()
        return original_flock(fd, operation)

    def post(name, worker_client, payload):
        try:
            responses[name] = worker_client.post(route, json=payload, headers=headers())
        except Exception as error:
            errors.append(error)

    monkeypatch.setattr(web, function, write)
    monkeypatch.setattr(web.fcntl, 'flock', flock)
    first = threading.Thread(name='first-web-worker', target=post, args=('first', client, payloads[0]))
    second = threading.Thread(name='second-web-worker', target=post, args=('second', second_client, payloads[1]))
    try:
        first.start()
        assert first_writing.wait(5)
        second.start()
        assert second_lock_attempt.wait(5)
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert not errors
    if route == '/api/config':
        assert [responses[key].status_code for key in ('first', 'second')] == [200, 200]
        saved = load_settings(config)
        assert saved.flush_seconds == 3 and saved.segment_seconds == 600
    else:
        assert responses['first'].status_code == 202
        assert responses['second'].status_code == 429
        assert len(list(queue.glob('*.json'))) == 32


def test_density_status_requires_both_fresh_channels_and_valid_inputs(setup):
    client, _, settings = setup
    state=dict(updated_monotonic=time.monotonic(),environment=dict(
        temperature_C=20.,humidity_pct=50.,pressure_hPa=1013.25,
        sht4x=dict(fresh=True),bmp280=dict(fresh=True)))
    atomic_json(settings.runtime_dir/'status.json',state)
    env=client.get('/api/status').json['environment']
    assert env['density_kg_m3']==pytest.approx(1.1993138954744933)
    assert env['density_legacy_kg_m3']==pytest.approx(1.198866258805397)
    assert env['density_co2_ppm']==400
    assert env['density_extrapolated'] is False
    for device in ('sht4x','bmp280'):
        state['environment'][device]['fresh']=False
        atomic_json(settings.runtime_dir/'status.json',state)
        assert client.get('/api/status').json['environment']['density_kg_m3'] is None
        state['environment'][device]['fresh']=True
    state['environment']['temperature_C']=5.
    atomic_json(settings.runtime_dir/'status.json',state)
    env=client.get('/api/status').json['environment']
    assert env['density_kg_m3']==pytest.approx(1.2677096381431936,rel=5e-5)
    assert env['density_extrapolated'] is True
    state['environment']['temperature_C']=20.
    state['updated_monotonic']-=10
    atomic_json(settings.runtime_dir/'status.json',state)
    assert client.get('/api/status').json['environment']['density_kg_m3'] is None


def test_status_remains_available_while_history_read_is_blocked(setup, monkeypatch):
    import threading
    client, _, _ = setup
    reading = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    history_results = []

    def blocked_history(*args, **kwargs):
        reading.set()
        assert release.wait(5), 'Test history reader was not released'
        return {'points': []}

    monkeypatch.setattr('pendulum_pi.web.query_history', blocked_history)

    def read_history():
        try:
            with client.application.test_client() as other:
                history_results.append(other.get('/api/history?start=100&end=200').status_code)
        finally:
            finished.set()

    worker = threading.Thread(target=read_history)
    worker.start()
    try:
        assert reading.wait(2)
        response = client.get('/api/status')
        assert response.status_code == 200
        assert not finished.is_set(), 'Status waited for the independent history query'
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert history_results == [200]


def test_history_chart_projection_preserves_values_gaps_and_cursor_identity(setup, monkeypatch):
    import copy
    from pendulum_pi.history import SERIES
    client, _, _ = setup
    point = dict(id=42, time=150, monotonic=300, elapsed_seconds=20,
                 session='analysis-session', recording_session='capture-session',
                 source='serial', segment='segment', boundary=['capture_loss'],
                 continuity={'timing': 't', 'motion': 'm', 'sht4x': 's', 'bmp280': 'b'},
                 gap_reason=None, config_revision='settings-hash',
                 density_kg_m3=1.2, density_legacy_kg_m3=1.19, density_extrapolated=True,
                 quality=dict(timebase='HOLDOVER', calibration_age_seconds=4,
                              window_learning=False, motion_learning=True,
                              utc={'diagnostic': 'large detail'}, sht4x={'detail': 'large detail'}),
                 settings=dict(target_period_s=2, estimator_model='recorded-model', unused='detail'),
                 capture=dict(drop_ir=0, drop_swing=2, seq=99, edge0_tcb0=123456),
                 unused_provenance={'large': 'x' * 10000})
    point.update({name: None if i % 3 == 0 else i / 100 for i, name in enumerate(SERIES)})
    original = copy.deepcopy(point)
    def chart_reader(*args, **kwargs):
        assert kwargs['chart'] is True
        return dict(points=[point], sessions=[{'session': 'analysis-session', 'start': 130}],
                    reduced=True, budget_limited=True, returned_points=1, time_semantics='Pi observation time')
    monkeypatch.setattr('pendulum_pi.web.query_history', chart_reader)
    response = client.get('/api/history?start=100&end=200')
    assert response.status_code == 200
    data = response.json
    assert data['representation'] == 'chart-v2'
    projected = data['points'][0]
    for key in ('id', 'time', 'monotonic', 'elapsed_seconds', 'session', 'recording_session',
                'source', 'segment', 'boundary', 'continuity', 'gap_reason', 'config_revision',
                'density_kg_m3', 'density_legacy_kg_m3', 'density_extrapolated', *SERIES):
        assert projected[key] == original[key]
    assert projected['quality'] == dict(timebase='HOLDOVER', calibration_age_seconds=4,
                                         window_learning=False, motion_learning=True)
    assert projected['settings'] == dict(target_period_s=2, estimator_model='recorded-model')
    assert projected['capture'] == dict(drop_ir=0, drop_swing=2)
    assert 'unused_provenance' not in projected
    assert 'edge0_tcb0' not in response.text
    assert data['sessions'] == [{'session': 'analysis-session', 'start': 130}]
    assert data['budget_limited'] and data['reduced']
    assert point == original  # No mutation of the full read result, let alone stored evidence.


def test_history_compression_negotiation_preserves_chart_response(setup, monkeypatch):
    import gzip
    import json
    client, _, _ = setup
    points = [dict(time=i, segment='same-segment', source='serial', window_period_s=2.0)
              for i in range(100)]
    monkeypatch.setattr('pendulum_pi.web.query_history', lambda *a, **k: dict(points=points))
    plain = client.get('/api/history?start=0&end=200')
    packed = client.get('/api/history?start=0&end=200', headers={'Accept-Encoding': 'gzip'})
    assert packed.headers['Content-Encoding'] == 'gzip'
    assert 'Accept-Encoding' in packed.headers['Vary']
    assert json.loads(gzip.decompress(packed.data)) == plain.json
    assert len(packed.data) < len(plain.data) // 3
    assert int(packed.headers['Content-Length']) == len(packed.data)
    refused = client.get('/api/history?start=0&end=200',
                         headers={'Accept-Encoding': 'gzip;q=0, *;q=1'})
    assert 'Content-Encoding' not in refused.headers
    assert refused.json == plain.json
