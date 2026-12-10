"""Operator observations annotate reports without changing capture continuity."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re

SCHEMA = 'pendulum-operator-context.v1'
STATION_REFERENCE_SCHEMA = 'pendulum-station-reference.v1'
STATION_REFERENCE_FILENAME = 'station-reference.json'
MAX_REFERENCE_EPOCH = 253402300799
POLICY = (
    'Mechanical and rating adjustments are annotations only: retain capture, PPS calibration, '
    'phase, swing pairing, complete cycles and rolling windows wherever capture continuity is verified. '
    'Actual resets, gaps and unverified joins remain separate. Times label operator-reported receipt '
    'context, not independently measured capture-event UTC; approximate times remain approximate. '
    'No closing time or exclusion duration is inferred. Changed operating settings can confound '
    'whole-run environmental associations; interpret them using operating-regime context.'
)
_HTML_START = '<!-- pendulum-operator-context:start -->'
_HTML_END = '<!-- pendulum-operator-context:end -->'
_MD_START = '<!-- pendulum-operator-context-markdown:start -->'
_MD_END = '<!-- pendulum-operator-context-markdown:end -->'


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f'{name} must be nonempty single-line text')
    return value.strip()


def load_station_reference(value=None):
    """Read an optional clean-period declaration without creating an observation."""
    if value is None:
        return None
    if isinstance(value, (str, Path)):
        with Path(value).open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError('Station reference exceeds 64 KiB')
        value = json.loads(raw)
    if (not isinstance(value, dict) or set(value) - {'schema', 'occurred_at', 'notes'}
            or value.get('schema') != STATION_REFERENCE_SCHEMA):
        raise ValueError('Invalid station reference schema or fields')
    label = _text(value.get('occurred_at'), 'occurred_at')
    try:
        stamp = datetime.fromisoformat(label.replace('Z', '+00:00'))
        if stamp.utcoffset() is None:
            raise ValueError('Missing timezone')
        stamp = stamp.astimezone(timezone.utc)
        if not valid_reference_epoch(stamp.timestamp()):
            raise ValueError('Timestamp out of range')
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError('Station reference requires an ISO datetime with timezone from 1970 through 9999') from exc
    notes = value.get('notes', '')
    if not isinstance(notes, str) or len(notes) > 4000 or any(ord(c) < 32 for c in notes):
        raise ValueError('Station reference notes must be single-line text of at most 4000 characters')
    return dict(occurred_at=stamp.isoformat(timespec='microseconds').replace('+00:00', 'Z'),
                source='operator-declared', title='Operator-declared clean pendulum reference boundary',
                notes=notes.strip())


def valid_reference_epoch(value):
    return type(value) in (int, float) and 0 <= value <= MAX_REFERENCE_EPOCH


def reference_epoch(reference):
    if reference is None:
        return None
    return datetime.fromisoformat(reference['occurred_at'].replace('Z', '+00:00')).timestamp()


def load_operator_context(value=None):
    """Validate observation metadata; never interpret observations as capture actions."""
    if value is None:
        return None
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Operator context must be a JSON object')
    if set(value) - {'schema', 'events'}:
        raise ValueError('Unknown operator context fields')
    if value.get('schema', SCHEMA) != SCHEMA:
        raise ValueError('Unsupported operator context schema')
    events = value.get('events', [])
    if not isinstance(events, list):
        raise ValueError('Operator events must be a list')
    normalized = []
    for event in events:
        if not isinstance(event, dict) or set(event) - {'receipt_utc', 'event', 'approximate', 'kind', 'id'}:
            raise ValueError('Invalid operator event fields')
        label = _text(event.get('receipt_utc'), 'receipt_utc')
        try:
            stamp = datetime.fromisoformat(label.replace('Z', '+00:00'))
        except ValueError as exc:
            raise ValueError('receipt_utc must be an aware ISO datetime') from exc
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError('receipt_utc must include a timezone')
        approximate = event.get('approximate')
        if type(approximate) is not bool:
            raise ValueError('approximate must be a boolean')
        item = dict(receipt_utc=stamp.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
                    event=_text(event.get('event'), 'event'), approximate=approximate)
        for key in ('kind', 'id'):
            if key in event:
                item[key] = _text(event[key], key)
        normalized.append(item)
    return dict(schema=SCHEMA, events=normalized) if normalized else None


def merge_operator_context(contexts):
    """Deduplicate observations inherited from independent reports, without joining data."""
    events = {}
    for value in contexts:
        context = load_operator_context(value)
        for event in context['events'] if context else []:
            identity = (event['receipt_utc'], event['event'], event.get('kind'), event['approximate'])
            if identity not in events:
                events[identity] = event
    result = sorted(events.values(), key=lambda e: (datetime.fromisoformat(e['receipt_utc'].replace('Z', '+00:00')),
                                                    e['event'], e.get('kind', ''), e['approximate']))
    return dict(schema=SCHEMA, events=result) if result else None


def annotate_capture_panels(panels, operator_context=None):
    """Copy audited physical panels, adding observations without regrouping them."""
    result = deepcopy(panels)
    context = load_operator_context(operator_context)
    if context:
        for panel in result:
            panel['operator_context'] = deepcopy(context)
            panel['operator_events_are_annotations'] = True
            panel['operator_context_policy'] = POLICY
    return result


def context_html(context, *, compact=False):
    context = load_operator_context(context)
    if not context:
        return ''
    events = ''.join('<li>' + html.escape(e['receipt_utc']) +
                     (' (approximate)' if e['approximate'] else ' (not marked approximate)') + ': ' +
                     html.escape(e['event']) + '</li>' for e in context['events'])
    if compact:
        return (_HTML_START + '<details id="operator-recording-context"><summary>Operator recording context</summary><ul>' +
                events + '</ul><p>' + html.escape(POLICY) + '</p></details>' + _HTML_END)
    return (_HTML_START + '<section id="operator-recording-context"><h2>Operator recording context</h2><p>' +
            html.escape(POLICY) + '</p><ul>' + events + '</ul></section>' + _HTML_END)


def _markdown_text(value):
    # Escape raw HTML and Markdown syntax, including links and image destinations.
    return re.sub(r'([\\`*_{}\[\]()#+.!|>~-])', r'\\\1', html.escape(value))


def context_markdown(context, *, compact=False):
    context = load_operator_context(context)
    if not context:
        return ''
    rows = ['- ' + e['receipt_utc'] + (' (approximate)' if e['approximate'] else ' (not marked approximate)') +
            ': ' + _markdown_text(e['event']) for e in context['events']]
    if compact:
        return (_MD_START + '\n<details>\n<summary>Operator recording context</summary>\n\n' +
                '\n'.join(rows) + '\n\n' + POLICY + '\n\n</details>\n' + _MD_END)
    return _MD_START + '\n## Operator recording context\n\n' + POLICY + '\n\n' + '\n'.join(rows) + '\n' + _MD_END


def _replace_section(text, start, end, content, *, markdown=False):
    pattern = re.escape(start) + r'.*?' + re.escape(end)
    if re.search(pattern, text, flags=re.S):
        return re.sub(pattern, lambda _: content, text, flags=re.S)
    if markdown:
        title = re.match(r'(# [^\n]*)(?:\n|$)', text)
        if title:
            return title.group(1) + '\n\n' + content + '\n\n' + text[title.end():].lstrip('\n')
        return content + '\n\n' + text
    heading = re.search(r'</h1\s*>', text, flags=re.I)
    body = re.search(r'<body\b[^>]*>', text, flags=re.I)
    insertion = heading.end() if heading else body.end() if body else 0
    return text[:insertion] + content + text[insertion:]


def apply_operator_context(directory, summary, context):
    """Annotate rendered text products and summary, preserving native data products.

    The source hash identifies canonical normalized observation content. The
    implementation hash identifies this module's bytes, without importing it.
    """
    context = load_operator_context(context)
    if not context:
        return summary
    summary['operator_context'] = context
    summary['operator_context_policy'] = POLICY
    canonical = json.dumps(context, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    summary.setdefault('provenance', {})['operator_context'] = dict(
        source_sha256=hashlib.sha256(canonical).hexdigest(),
        source_basis='canonical normalized operator-context JSON (UTF-8)',
        implementation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    directory = Path(directory)
    compact = (summary.get('package') in {'pps', 'swing'} or
               summary.get('schema') in {'pendulum_analysis.pps.v1', 'pendulum-clock-swing-suite.v1'})
    for name, start, end, content, markdown in (
        ('report.html', _HTML_START, _HTML_END, context_html(context, compact=compact), False),
        ('report.md', _MD_START, _MD_END, context_markdown(context, compact=compact), True),
    ):
        path = directory / name
        if path.is_file():
            path.write_text(_replace_section(path.read_text(encoding='utf-8'), start, end, content,
                                             markdown=markdown), encoding='utf-8')
    return summary
