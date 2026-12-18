"""Cursor checks for synthetic plain and compressed backup journals."""
from contextlib import contextmanager
import gzip
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/backup_client.py'
SPEC = importlib.util.spec_from_file_location('backup_journal_client', SCRIPT)
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)

BLOCK_SIZE = 1024 * 1024


def test_compressed_cursors_across_blocks_use_one_forward_read(tmp_path, monkeypatch):
    original = b'x' * (BLOCK_SIZE - 1) + b'\n\n' + b'y' * BLOCK_SIZE + b'\n'
    journal = tmp_path / 'ANALYSIS.jsonl.gz'
    journal.write_bytes(gzip.compress(original))
    open_gzip = gzip.open
    opens = []

    @contextmanager
    def forward_only(path, mode):
        opens.append(path)
        with open_gzip(path, mode) as stream:
            yield SimpleNamespace(read=stream.read)

    monkeypatch.setattr(backup.gzip, 'open', forward_only)
    for offset in (BLOCK_SIZE, BLOCK_SIZE + 1, len(original)):
        backup.verify_journal_cursor(journal, offset)
    assert opens == [journal] * 3
    with pytest.raises(ValueError, match='complete journal line boundary'):
        backup.verify_journal_cursor(journal, len(original) - 1)


@pytest.mark.parametrize('compressed', [False, True])
def test_zero_and_invalid_cursors_on_plain_or_compressed_journals(tmp_path, compressed):
    original = b'{}\n{}'
    journal = tmp_path / ('RAW.jsonl.gz' if compressed else 'RAW.jsonl')
    journal.write_bytes(gzip.compress(original) if compressed else original)
    backup.verify_journal_cursor(journal, 0)
    backup.verify_journal_cursor(journal, 3)
    with pytest.raises(ValueError, match='Invalid analysis replay cursor'):
        backup.verify_journal_cursor(journal, -1)
    with pytest.raises(ValueError, match='exceeds protected journal prefix'):
        backup.verify_journal_cursor(journal, len(original) + 1)
    with pytest.raises(ValueError, match='complete journal line boundary'):
        backup.verify_journal_cursor(journal, len(original))


@pytest.mark.parametrize('offset', [0, 3])
@pytest.mark.parametrize('damage', ['crc', 'truncated'])
def test_compressed_cursor_still_validates_trailer_after_the_boundary(tmp_path, damage, offset):
    journal = tmp_path / 'ANALYSIS.jsonl.gz'
    contents = bytearray(gzip.compress(b'{}\n' * BLOCK_SIZE))
    if damage == 'crc':
        contents[-8] ^= 1
        expected = gzip.BadGzipFile
    else:
        del contents[-2:]
        expected = EOFError
    journal.write_bytes(contents)
    with pytest.raises(expected):
        backup.verify_journal_cursor(journal, offset)
