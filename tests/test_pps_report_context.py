"""Presentation-only checks using synthetic PPS results and recording context."""
from copy import deepcopy
from html.parser import HTMLParser
import re

import pytest

from pendulum_analysis.pps_presentation import render


class Document(HTMLParser):
    """Small DOM sufficient to inspect headings and disclosure boundaries."""

    def __init__(self, html):
        super().__init__()
        self.root = dict(tag='root', attrs={}, children=[], parent=None)
        self.stack = [self.root]
        self.nodes = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = dict(tag=tag, attrs=dict(attrs), children=[], parent=self.stack[-1])
        self.stack[-1]['children'].append(node)
        self.nodes.append(node)
        if tag not in {'img', 'br', 'hr', 'meta', 'link', 'input'}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]['tag'] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1]['children'].append(data)

    @staticmethod
    def text(node):
        if isinstance(node, str):
            return node
        return ' '.join(Document.text(child) for child in node['children'])

    def identified(self, identity):
        matches = [n for n in self.nodes if n['attrs'].get('id') == identity]
        assert len(matches) == 1, f'Expected one element #{identity}'
        return matches[0]

    @staticmethod
    def within(node, ancestor):
        while node is not None:
            if node is ancestor:
                return True
            node = node['parent']
        return False


@pytest.fixture
def summary():
    return dict(
        epochs=[dict(analysis_epoch='group-0001:e0', session='synthetic-session',
                     records=120, eligible=118, excluded=2,
                     first_receipt_utc='2026-01-01T00:00:00Z',
                     last_receipt_utc='2026-01-01T00:01:59Z', utc_records=120,
                     inferred_utc_records=0)],
        pooled_statistics=dict(n=118, mean=-0.125),
        shared_panels=dict(pps=dict(spot_latency_records=120,
                                   eligible_frequency_intervals=118), regression={}),
        warnings=[], excluded=[], gaps=[])


@pytest.fixture
def context():
    return dict(
        integrity=dict(
            host_clock_audit=dict(findings=[dict(
                panel='part-0001', approximate_wall_clock_correction_s=33.264283,
                labels_preserved=True, selection_labels_reconstructed=True,
                pre_correction_receipt_utc_uncertain=True,
                streams=dict(PCPS=dict(
                    wall_receipt_delta_s=34.264283,
                    same_session_receipt_delta_ms=1000.125,
                    raw_rows=[dict(host_receipt_utc='2026-01-01T00:00:00Z',
                                   text='synthetic raw receipt witness')],
                    affected_pre_correction_range=dict(
                        first_sequence=10, last_sequence=20,
                        first_recorded_receipt_utc='2026-01-01T00:00:00Z',
                        last_recorded_receipt_utc='2026-01-01T00:00:10Z'),
                    continuous_capture_evidence=dict(interval_ticks=16000000))))]),
            irregular_pps_capture_intervals=[], clock_repair=dict(source_audit_records=[])),
        reuse=dict(reports=[
            dict(package='pps', panel='part-0001', action='computed',
                 analysis_origin=dict(commit='a' * 40)),
            dict(package='pps', panel='part-0002', action='reused',
                 analysis_origin=dict(commit='b' * 40)),
            dict(package='swing', panel='part-0003', action='reused',
                 analysis_origin=dict(commit='c' * 40))]),
        links=dict(integrity='synthetic-integrity.json', reuse='synthetic-reuse.json',
                   dataset='synthetic-dataset.html'), clock_plots=[])


def test_results_lead_and_support_is_collapsed(tmp_path, summary, context):
    result = render(tmp_path, summary, context=context)
    doc = Document(result['html'])
    headings = [Document.text(n).strip() for n in doc.nodes if n['tag'] == 'h2']
    assert headings == ['Overview', 'Capture timing', 'Frequency and stability',
                        'Environment', 'Data quality and recording context']
    quality = doc.identified('data-quality')
    assert quality['tag'] == 'h2'
    terms = doc.identified('report-terms')
    clock = doc.identified('receipt-clock-context')
    reuse = doc.identified('analysis-reuse-audit')
    for disclosure in (terms, clock, reuse):
        assert disclosure['tag'] == 'details'
        assert 'open' not in disclosure['attrs']
    positions = {id(node): i for i, node in enumerate(doc.nodes)}
    capture = next(n for n in doc.nodes if n['tag'] == 'h2'
                   and Document.text(n).strip() == 'Capture timing')
    assert positions[id(terms)] < positions[id(capture)]
    assert positions[id(quality)] < positions[id(clock)] < positions[id(reuse)]
    quality_links = [n for n in doc.nodes if n['tag'] == 'a'
                     and n['attrs'].get('href') == '#data-quality']
    assert quality_links
    note = quality_links[0]['parent']
    assert note['tag'] == 'p'
    assert len(Document.text(note).split()) < 65
    assert positions[id(note)] < positions[id(capture)]
    for term in ('Session', 'Recording segment', 'Receiver group', 'Part', 'Epoch',
                 'Run', 'Environmental baseline group'):
        assert term.lower() in Document.text(terms).lower()
    assert '#data-quality' in result['markdown']


def test_clock_evidence_is_retained_below_results(tmp_path, summary, context):
    doc = Document(render(tmp_path, summary, context=context)['html'])
    clock = doc.identified('receipt-clock-context')
    text = Document.text(clock)
    assert 'part-0001' in text
    # Accept sensible display rounding and optional thousands separators.
    assert '33.26' in text
    assert '34.26' in text
    assert re.search(r'1[,]?000\.1', text)
    assert re.search(r'16[,]?000[,]?000', text)
    assert re.search(r'uncertain|uncertainty', text, re.I)
    assert re.search(r'preserv|original', text, re.I)
    assert re.search(r'reconstruct', text, re.I)
    assert 'synthetic-integrity.json' in render(tmp_path, summary, context=context)['html']


def test_reuse_is_pps_only_and_preserves_origin_revisions(tmp_path, summary, context):
    doc = Document(render(tmp_path, summary, context=context)['html'])
    reuse = doc.identified('analysis-reuse-audit')
    text = Document.text(reuse)
    assert 'part-0001' in text and 'part-0002' in text
    assert 'part-0003' not in text
    assert 'aaaaaaa' in text and 'bbbbbbb' in text
    assert 'ccccccc' not in text
    assert re.search(r'computed', text, re.I)
    assert re.search(r'reused', text, re.I)
    assert re.search(r'1\s+PPS.*?computed;\s*1\s+reused', text, re.I)
    rows = [n for n in doc.nodes if n['tag'] == 'tr'
            and Document.within(n, reuse)
            and ('part-0001' in Document.text(n) or 'part-0002' in Document.text(n))]
    assert len(rows) == 2


@pytest.mark.parametrize('supplied_context', [
    None, {}, {'integrity': {}},
    {'integrity': {'host_clock_audit': None}},
    {'integrity': {'irregular_pps_capture_intervals': [],
                   'clock_repair': {'source_audit_records': []}}},
])
def test_absent_clock_audit_is_not_a_clean_clock_claim(tmp_path, summary, supplied_context):
    result = render(tmp_path, summary, context=supplied_context)
    doc = Document(result['html'])
    text = Document.text(doc.root)
    assert not any(n['attrs'].get('id') == 'receipt-clock-context' for n in doc.nodes)
    assert re.search(r'clock.discontinuity audit was not supplied', text, re.I)
    assert not re.search(r'no (?:Pi )?clock (?:issues|adjustments|discontinuities)|clock checks? passed',
                         text, re.I)


def test_missing_reconstruction_flag_remains_unknown(tmp_path, summary, context):
    finding = context['integrity']['host_clock_audit']['findings'][0]
    del finding['selection_labels_reconstructed']
    doc = Document(render(tmp_path, summary, context=context)['html'])
    text = Document.text(doc.identified('receipt-clock-context'))
    assert not re.search(r'labels (?:were|have been) reconstructed|'
                         r'labels have not been retrospectively reconstructed', text, re.I)
    assert re.search(r'uncertain|uncertainty', text, re.I)
    assert re.search(r'preserv', text, re.I)


def test_clock_plot_is_retained_once_inside_clock_details(tmp_path, summary, context):
    plots = tmp_path / 'plots'
    plots.mkdir()
    # The presenter tests file existence and emits links; it does not decode images.
    (plots / 'synthetic-clock.png').write_bytes(b'synthetic plot placeholder')
    context['clock_plots'] = [dict(panel='part-0001', path='plots/synthetic-clock.png')]
    doc = Document(render(tmp_path, summary, context=context)['html'])
    images = [n for n in doc.nodes if n['tag'] == 'img'
              and n['attrs'].get('src') == 'plots/synthetic-clock.png']
    assert len(images) == 1
    assert Document.within(images[0], doc.identified('receipt-clock-context'))


@pytest.mark.parametrize('has_context', [False, True])
def test_quality_does_not_hide_missing_or_adverse_evidence(tmp_path, summary, context, has_context):
    summary['warnings'] = ['Synthetic incomplete witness coverage.']
    summary['excluded'] = [dict(path='synthetic-segment', reason='missing measurement file')]
    before_summary, before_context = deepcopy(summary), deepcopy(context)
    result = render(tmp_path, summary, context=context if has_context else None)
    doc = Document(result['html'])
    text = Document.text(doc.root)
    assert 'Synthetic incomplete witness coverage.' in text
    assert 'synthetic-segment' in text and 'missing measurement file' in text
    assert not re.search(r'\ball checks passed\b|\bquality(?: status)?\s*:\s*OK\b', text, re.I)
    if not has_context:
        assert re.search(r'unavailable|not supplied|not provided|unknown|not loaded', text, re.I)
    assert summary == before_summary
    assert context == before_context
