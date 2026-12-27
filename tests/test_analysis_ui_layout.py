"""Keep observational charts independent of the scientific analysis workspace."""
from html.parser import HTMLParser
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'src/rems/static'


class DashboardLayout(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}
        self.tabs = {}
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        ident = attrs.get('id')
        tab = next((value for _, value in reversed(self.stack)
                    if value and value.startswith('tab-')), None)
        if ident:
            assert ident not in self.ids, f'Duplicate id: {ident}'
            self.ids[ident] = tab
        if 'data-tab' in attrs:
            self.tabs[attrs['data-tab']] = attrs.get('aria-selected')
        if tag not in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
                       'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            self.stack.append((tag, ident))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def test_history_and_analysis_have_separate_controls_and_panels():
    layout = DashboardLayout()
    layout.feed((STATIC / 'index.html').read_text())
    assert layout.tabs['analysis'] == 'false'
    for ident in ('context-registry', 'context-form', 'context-summary',
                  'response-details', 'response-summary', 'analysis-range',
                  'analysis-refresh', 'context-range'):
        assert ident not in layout.ids
    for ident in ('history-range', 'history-refresh', 'outdoor-overlay',
                  'chart-temp', 'chart-rh', 'chart-dew', 'chart-ah',
                  'chart-frig-temp', 'chart-frig-rh', 'chart-delta-ah',
                  'chart-outdoor-delta-temp', 'chart-outdoor-delta-ah'):
        assert layout.ids[ident] == 'tab-history'
    assert 'context-overlay' not in layout.ids
    assert 'environment-trends' not in layout.ids


def test_history_no_longer_fetches_or_renders_context():
    history = (STATIC / 'js/views/history.js').read_text()
    charts = (STATIC / 'js/components/charts.js').read_text()
    analysis = (STATIC / 'js/views/environmental.js').read_text()
    navigation = (STATIC / 'js/core/navigation.js').read_text()
    assert 'loadChartContext' not in history
    assert 'loadEnvironmentalResponse' not in history
    assert 'options.context' not in charts
    assert 'Recorded context' not in charts
    assert 'Nearby recorded events' not in charts
    assert 'loadRegistry' not in analysis + navigation
    assert 'loadEnvironmentalResponse' not in analysis + navigation
    assert 'loadScientificAnalysis(options)' in analysis
    assert "if(id==='analysis')loadAnalysis()" in navigation
