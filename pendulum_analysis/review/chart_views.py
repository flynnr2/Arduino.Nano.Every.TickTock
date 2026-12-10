"""Render native selectors for related views of one analysis."""
from html import escape


def chart_switcher(selectors, panels):
    """Render panels keyed by their selector values in order, joined with ':'."""
    controls = []
    default = []
    for label, choices in selectors:
        default.append(choices[0][0])
        options = ''.join(f'<option value="{escape(key, quote=True)}">{escape(name)}</option>'
                          for key, name in choices)
        controls.append(f'<label>{escape(label)}<select data-chart-select>{options}</select></label>')
    initial = ':'.join(default)
    views = []
    for key, body in panels:
        visibility = '' if key == initial else ' hidden'
        views.append(f'<div data-chart-view="{escape(key, quote=True)}"{visibility}>{body}</div>')
    return ('<div data-chart-switcher><div class="chart-switch-controls">'
            + ''.join(controls) + '</div>' + ''.join(views) + '</div>')
