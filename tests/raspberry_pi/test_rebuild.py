"""Atomic replacement, raw-only replay, archive recovery and live continuation."""
from dataclasses import replace
import gzip
import hashlib
import json
import sqlite3

import pytest

from pendulum_pi.analysis import Analysis
from pendulum_pi.common import atomic_json
from pendulum_pi.display import MEAN_MODEL
from pendulum_pi.history import DATABASE, _connect, query_history
from pendulum_pi.priming import CHECKPOINT
from pendulum_pi.rebuild import rebuild_history
from test_analysis_pipeline import rig, captures, catch_up


def old_history(settings):
    connection = _connect(settings.data_dir/DATABASE)
    connection.execute('CREATE TABLE obsolete (value TEXT)')
    connection.execute("INSERT INTO obsolete VALUES ('600-second results')")
    connection.execute("INSERT INTO observations (time,session,segment,source,payload) VALUES (1,'old','old','serial','{}')")
    connection.commit()
    connection.close()


@pytest.mark.parametrize('raw_only', [False, True])
def test_rebuild_replaces_old_results_and_replays_captures(rig, raw_only):
    if raw_only:
        # This change follows the startup diagnostic on the fixture's clock.
        rig.recorder.event('display', 'configuration', msg='{"target_period_s":3}',
                           received_mono=1000.)
    captures(rig, 0, 650)
    rig.recorder.sync()
    if raw_only:
        path = rig.recorder.path/'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['files'].pop('ANALYSIS.jsonl')
        atomic_json(path, manifest)
        # A crash can leave uncommitted CSV rows and zero-filled tails beyond
        # the last durable manifest. Only the committed prefix is replayable.
        for name in ('RAW.jsonl', 'PCSW.CSV', 'PCPS.CSV', 'PI.CSV'):
            with (rig.recorder.path/name).open('ab') as stream:
                stream.write(b'\x00'*128)
    old_history(rig.settings)
    report = rebuild_history(rig.settings, progress=lambda _: None)
    assert report['records'] == 650+324
    assert not report['missing']
    connection = sqlite3.connect(rig.settings.data_dir/DATABASE)
    assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='obsolete'").fetchone()
    assert connection.execute('SELECT MIN(time) FROM observations').fetchone()[0] > 1
    assert connection.execute("SELECT DISTINCT json_extract(payload,'$.settings.estimator_model') FROM observations").fetchall() == [(MEAN_MODEL,)]
    connection.close()
    points = query_history(rig.settings.data_dir, 1_800_000_000., 1_800_000_650.)['points']
    assert points[-1]['settings']['window_periods'] == 300
    assert points[-1]['window_period_s'] == pytest.approx(2.)
    assert not points[-1]['quality']['window_learning']
    assert points[-1]['quality']['pps_status'] == 'LOCKED'
    if raw_only:
        assert points[-1]['settings']['target_period_s'] == 3
        assert points[-1]['window_rate_s_day'] == pytest.approx(43200.)
    if not raw_only:
        worker = Analysis(rig.settings)
        try:
            assert worker.step() == 0
            before = worker.connection.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
            captures(rig, 650, 670)
            rig.recorder.sync()
            catch_up(worker)
            assert worker.display.window.snapshot(True)['count'] == 300
            assert worker.latest['CSW']['seq'] == 334
            assert worker.connection.execute('SELECT COUNT(*) FROM observations').fetchone()[0] > before
        finally:
            worker.close()


def test_corrupt_input_does_not_replace_existing_database(rig):
    captures(rig, 0, 10)
    rig.recorder.sync()
    old_history(rig.settings)
    with (rig.recorder.path/'ANALYSIS.jsonl').open('r+b') as stream:
        stream.write(b'!')
    with pytest.raises(ValueError):
        rebuild_history(rig.settings, progress=lambda _: None)
    with sqlite3.connect(rig.settings.data_dir/DATABASE) as connection:
        assert connection.execute('SELECT * FROM obsolete').fetchone() == ('600-second results',)


def test_rebuild_does_not_read_journal_from_combined_archive(rig):
    captures(rig, 0, 650)
    rig.recorder.sync()
    archive = rig.settings.data_dir.parent/'archive'
    identity = rig.recorder.path.relative_to(rig.settings.data_dir)
    target = archive/identity
    target.mkdir(parents=True)
    source = rig.recorder.path/'ANALYSIS.jsonl'
    payload = gzip.compress(source.read_bytes())
    manifest = (rig.recorder.path/'manifest.json').read_bytes()
    files = {'ANALYSIS.jsonl.gz': payload, 'manifest.json': manifest}
    for name, data in files.items():
        (target/name).write_bytes(data)
    atomic_json(target/'archive.json', dict(format_version=1, id=identity.as_posix(), files={
        name: dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        for name, data in files.items()
    }))
    source.unlink()
    settings = replace(rig.settings, archive_dir=archive)
    report = rebuild_history(settings, progress=lambda _: None)
    assert not report['installed']
    assert report['missing'] == [dict(path=identity.as_posix(),
                                      reason=f'No retained or archived ANALYSIS.jsonl for {identity}')]


@pytest.mark.parametrize('compressed', [False, True])
def test_split_archive_replays_using_nano_manifest(rig, compressed):
    captures(rig, 0, 650)
    rig.recorder.sync()
    source = rig.recorder.path
    rig.recorder.close()
    identity = source.relative_to(rig.settings.data_dir)
    archive = rig.settings.data_dir.parent/'archive'
    replay = archive/'.replay'/identity
    replay.mkdir(parents=True)
    filename = 'ANALYSIS.jsonl'
    raw = (source/filename).read_bytes()
    (source/filename).unlink()
    payload = gzip.compress(raw) if compressed else raw
    member = filename+'.gz' if compressed else filename
    (replay/member).write_bytes(payload)
    atomic_json(replay/'archive.json', dict(format_version=2, kind='replay', id=identity.as_posix(),
                files={member: dict(bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())}))
    nano = archive/identity
    nano.parent.mkdir(parents=True)
    source.rename(nano)
    atomic_json(nano/'archive.json', dict(format_version=2, kind='nano', id=identity.as_posix(),
                files={path.name: dict(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                       for path in nano.iterdir() if path.is_file()}))
    settings = replace(rig.settings, archive_dir=archive)
    report = rebuild_history(settings, progress=lambda _: None)
    assert report['installed']
    assert report['records'] == 974
    assert report['segments'] == [dict(path=identity.as_posix(), input=filename, records=974)]

    (replay/member).write_bytes(b'invalid payload')
    with pytest.raises(ValueError, match='Replay archive checksum/size mismatch'):
        rebuild_history(settings, progress=lambda _: None)


@pytest.mark.parametrize('retired', [False, True])
def test_missing_modern_journal_preserves_history_and_reports_exact_reason(rig, retired):
    captures(rig, 0, 20)
    rig.recorder.sync()
    source = rig.recorder.path
    rig.recorder.close()
    journal = source/'ANALYSIS.jsonl'
    offset = journal.stat().st_size
    identity = source.relative_to(rig.settings.data_dir).as_posix()
    journal.unlink()
    old_history(rig.settings)
    target = rig.settings.data_dir/DATABASE
    checkpoint = rig.settings.data_dir/CHECKPOINT
    checkpoint.write_bytes(b'last saved checkpoint')
    if retired:
        with sqlite3.connect(target) as connection:
            connection.execute('CREATE TABLE analysis_retired (path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
            connection.execute('INSERT INTO analysis_retired VALUES (?,?)', (identity, offset))
    report = rebuild_history(rig.settings, progress=lambda _: None)
    assert not report['installed']
    reason = (f'Analysis replay journal retired at committed offset {offset}' if retired
              else f'No retained or archived ANALYSIS.jsonl for {identity}')
    assert report['missing'] == [dict(path=identity, reason=reason)]
    assert (source/'RAW.jsonl').is_file()
    assert checkpoint.read_bytes() == b'last saved checkpoint'
    with sqlite3.connect(target) as connection:
        assert connection.execute('SELECT * FROM obsolete').fetchone() == ('600-second results',)
