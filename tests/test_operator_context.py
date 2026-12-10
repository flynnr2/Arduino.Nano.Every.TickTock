"""Synthetic observations must not alter audited capture populations."""
from copy import deepcopy
import hashlib
import json

import pytest

from pendulum_analysis import operator_context as module
from pendulum_analysis.operator_context import (
    annotate_capture_panels, apply_operator_context, load_operator_context, merge_operator_context,
)


def observation(**changes):
    event = dict(receipt_utc='2031-04-05T12:30:00+02:00', event='Rating setting adjusted',
                 approximate=True, kind='mechanical', id='synthetic-adjustment')
    event.update(changes)
    return {'events': [event]}


def test_loading_normalizes_utc_preserves_order_and_supports_file(tmp_path):
    value = observation()
    value['events'].append(dict(receipt_utc='2031-04-05T10:00:00Z', event='Door opened', approximate=False))
    path = tmp_path/'context.json'
    path.write_text(json.dumps(value))
    result = load_operator_context(path)
    assert result['schema'] == 'pendulum-operator-context.v1'
    assert result['events'][0]['receipt_utc'] == '2031-04-05T10:30:00Z'
    assert result['events'][1]['receipt_utc'] == '2031-04-05T10:00:00Z'
    assert result['events'][0]['id'] == 'synthetic-adjustment'
    assert load_operator_context(result) == result
    assert value['events'][0]['receipt_utc'].endswith('+02:00')


@pytest.mark.parametrize('value', [None, {}, {'events': []}])
def test_empty_context_is_absent(value):
    assert load_operator_context(value) is None


@pytest.mark.parametrize('value', [[], {'events': {}}, {'schema': 'unknown'}, {'split': True},
    {'events': [None]}, observation(event=' '), observation(event='two\nlines'),
    observation(receipt_utc='2031-04-05'), observation(receipt_utc='invalid'),
    observation(approximate=1), observation(approximate=None), observation(kind=3),
    observation(id=''), observation(split_capture=True)])
def test_invalid_metadata_and_capture_actions_rejected(value):
    with pytest.raises(ValueError):
        load_operator_context(value)


def test_audited_physical_panels_remain_unchanged_and_independent():
    panels = [dict(id='receiver-a', session='s-a', counts={'CPS': 60, 'CSW': 30},
                   coverage={'first_sequence': 10, 'last_sequence': 39}, rows=[10, 11]),
              dict(id='receiver-b', session='s-b', counts={'CPS': 20, 'CSW': 10},
                   coverage={'first_sequence': 0, 'last_sequence': 9}, reset=True)]
    before = deepcopy(panels)
    result = annotate_capture_panels(panels, observation())
    assert panels == before
    assert len(result) == 2
    for original, annotated in zip(panels, result):
        assert all(annotated[k] == v for k, v in original.items())
        assert annotated['operator_events_are_annotations']
        assert 'Actual resets, gaps and unverified joins remain separate' in annotated['operator_context_policy']
    result[0]['counts']['CSW'] = 99
    result[0]['operator_context']['events'][0]['event'] = 'changed copy'
    assert panels == before
    assert result[1]['operator_context']['events'][0]['event'] == 'Rating setting adjusted'
    assert annotate_capture_panels(panels) == before


def test_report_annotations_are_safe_idempotent_and_preserve_native_products(tmp_path):
    (tmp_path/'report.html').write_text('<html><body><h1>Native analysis</h1><p>Native results</p></body></html>')
    table = '| Name   | Value |\n| ------ | ----- |\n| Native | 59    |\n'
    (tmp_path/'report.md').write_text('# Native analysis\n\nNative results\n\n' + table)
    for folder, name in [('csv', 'intervals.csv.gz'), ('plots', 'timeline.png')]:
        (tmp_path/folder).mkdir()
        (tmp_path/folder/name).write_bytes(b'synthetic native artifact')
    products = {p: p.read_bytes() for folder in ('csv', 'plots') for p in (tmp_path/folder).iterdir()}
    summary = dict(complete=True, records=60, valid=59, epochs=2, provenance={'native': 'retained'})
    context = observation(event='<script>alert(1)</script> [click](https://example.invalid)')
    result = apply_operator_context(tmp_path, summary, context)
    first = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    assert apply_operator_context(tmp_path, summary, context) == result
    assert {p: p.read_bytes() for p in first} == first
    assert all(p.read_bytes() == content for p, content in products.items())
    assert result['records'] == 60 and result['valid'] == 59 and result['epochs'] == 2
    assert result['provenance']['native'] == 'retained'
    assert result['provenance']['operator_context']['implementation_sha256'] == hashlib.sha256(
        module.Path(module.__file__).read_bytes()).hexdigest()
    html = (tmp_path/'report.html').read_text()
    markdown = (tmp_path/'report.md').read_text()
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert '<script>' not in markdown and r'\[click\]' in markdown
    assert html.index('</h1>') < html.index('Operator recording context') < html.index('Native results')
    assert markdown.startswith('# Native analysis\n\n')
    assert markdown.index('Operator recording context') < markdown.index('Native results')
    assert markdown.endswith(table)
    for text in (html, markdown):
        assert 'approximate' in text
        assert 'No closing time or exclusion duration is inferred' in text
        assert 'confound' in text
    assert not (tmp_path/'summary.json').exists()
    old_hash = result['provenance']['operator_context']['source_sha256']
    changed = apply_operator_context(tmp_path, summary, observation(event='New observation'))
    assert 'New observation' in (tmp_path/'report.html').read_text()
    assert '&lt;script&gt;' not in (tmp_path/'report.html').read_text()
    assert changed['provenance']['operator_context']['source_sha256'] != old_hash


def test_absent_context_does_not_write_or_mutate_report(tmp_path):
    summary = {'records': 1}
    assert apply_operator_context(tmp_path, summary, None) is summary
    assert not list(tmp_path.iterdir())
    assert summary == {'records': 1}


def test_merge_deduplicates_context_only_and_sorts_aware_timestamps():
    a = observation()
    b = observation(receipt_utc='2031-04-05T10:20:00Z', event='Door opened', approximate=False)
    alias = observation(receipt_utc='2031-04-05T10:30:00Z', id='another-context-id')
    before = deepcopy([a, b, alias])
    merged = merge_operator_context([None, a, b, alias])
    assert len(merged['events']) == 2
    assert merged['events'][0]['event'] == 'Door opened'
    assert [a, b, alias] == before
    assert merge_operator_context([None, {}]) is None


def test_pps_context_is_compact_without_losing_observations_or_policy(tmp_path):
    (tmp_path/'report.html').write_text('<h1>PPS</h1><h2>Overview</h2>')
    (tmp_path/'report.md').write_text('# PPS\n\n## Overview\n')
    summary = dict(schema='pendulum_analysis.pps.v1')
    context = observation(event='Rating setting adjusted')
    apply_operator_context(tmp_path, summary, context)
    for name in ['report.html', 'report.md']:
        text = (tmp_path/name).read_text()
        assert '<summary>Operator recording context</summary>' in text
        assert 'Rating setting adjusted' in text
        assert 'Actual resets, gaps and unverified joins remain separate' in text
        assert text.index('Rating setting adjusted') < text.index('</details>')
    assert summary['operator_context'] == load_operator_context(context)
