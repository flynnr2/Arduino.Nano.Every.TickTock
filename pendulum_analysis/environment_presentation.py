"""Environmental model presentation policy, independent of fitting and scores."""

PREFERRED_ENVIRONMENT_MODEL = 'temperature_density'
PREFERRED_ENVIRONMENT_LABEL = 'Temperature + CIPM-2007 air density (preferred)'
ENVIRONMENT_PREFERENCE = (
    'Temperature + CIPM-2007 air density is the preferred environmental model. '
    'This is a presentation and interpretation preference, not a claim that it wins '
    'every held-out comparison. All comparison models, matched populations and '
    'chronological validation results are retained; no environmental correction is applied.'
)


def preferred_first(records):
    """Prioritize the preferred model without changing records or fitted values."""
    return sorted(records, key=lambda row: row.get('channel') != PREFERRED_ENVIRONMENT_MODEL)


def preference_metadata(records=(), *, unavailable_reason=None):
    """Expose the requested model and its actual fit status without a fallback."""
    selected = [row for row in records if row.get('channel') == PREFERRED_ENVIRONMENT_MODEL]
    statuses = [dict(**{key: row[key] for key in ('response_kind', 'epoch') if key in row},
                     status=row.get('status', 'unavailable')) for row in selected]
    available = any(row['status'] == 'available' or 'adjusted slopes withheld' in row['status'] for row in statuses)
    reason = ('; '.join(sorted({row['status'] for row in statuses})) if selected else unavailable_reason or 'No matched temperature and density fit is available.') if not available else None
    return dict(preferred_environment_model=PREFERRED_ENVIRONMENT_MODEL,
        preferred_environment_model_status=dict(label=PREFERRED_ENVIRONMENT_LABEL,
            available=available,
            fits=statuses,
            unavailable_reason=reason,
            interpretation=ENVIRONMENT_PREFERENCE))


def preferred_frame_first(frame):
    """Order a model table for display, preserving its columns and dtypes."""
    if 'channel' not in frame:
        return frame.copy()
    return frame.sort_values('channel', key=lambda values: values.ne(PREFERRED_ENVIRONMENT_MODEL), kind='stable').copy()
