"""Static contract tests for the cached scientific workspace.

Runtime/browser checks supplement these tests; no Node dependency is required.
"""
from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / "src/rems/static"


def test_scientific_workspace_is_isolated_from_existing_tabs():
    from test_analysis_ui_layout import DashboardLayout
    layout = DashboardLayout()
    layout.feed((STATIC / "index.html").read_text())
    for name in (
        "science-hours", "science-refresh", "science-joint-status", "science-frig-status",
        "science-baseline", "science-combined", "science-equipment", "science-comparison",
        "science-runs-panel", "science-quality", "science-run-drawer",
        "science-run-source", "science-comparison-mode", "science-cycle-mode",
    ):
        assert layout.ids[name] == "tab-analysis"
    assert layout.tabs["analysis"] == "false"
    assert "context-registry" not in layout.ids
    assert "response-details" not in layout.ids


def test_scientific_requests_read_only_cached_reports():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    assert set(re.findall(r"/api/[a-z-]+", script)) == {
        "/api/joint-analysis", "/api/frigidaire-analysis",
    }
    assert "method:" not in script
    assert "PAGE_SIZE=25" in script
    assert "revision}),{cache:'no-store',signal}" in script
    assert "result.revision!==revision" in script
    assert "res.status===409" in script
    assert "generation!==epoch" in script
    assert "innerHTML" not in script


def test_cached_worker_refresh_is_tab_scoped_and_run_inspection_lazy():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    refresh = (STATIC / "js/core/refresh.js").read_text()
    navigation = (STATIC / "js/core/navigation.js").read_text()
    assert "if($('tab-analysis').hidden)return;" in script
    assert "if(!$('science-runs-panel').open||$('tab-analysis').hidden)return;" in script
    assert "requested===24||unsettled?55000:295000" in script
    assert "st.report.revision!==d.revision" in script
    assert "loadAnalysis({automatic:true})" in refresh
    assert "bindScientificAnalysis();" in navigation
    assert "showing last received snapshot" in script
    assert "Stale snapshot" in script


def test_no_data_is_distinct_from_zero_and_baseline_not_an_actuator():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    assert "typeof v==='number'&&Number.isFinite(v)" in script
    assert "Insufficient qualifying observations" in script
    assert "No common meter coverage; energy and cost unavailable" in script
    assert "not a control command" in script
    assert "not 24-hour forecasts or causal savings estimates" in script
    html = (STATIC / "index.html").read_text()
    assert "Observation only" in html
    assert "value=\"24\">24 hours" in html
    assert "value=\"168\">7 days" in html
    assert "value=\"672\">28 days" in html


def test_baseline_permanent_at_top_and_every_analysis_disclosure_closed():
    from html.parser import HTMLParser

    class AnalysisSections(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_analysis = False
            self.sections = []
            self.disclosures = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if attrs.get("id") == "tab-analysis":
                self.in_analysis = True
            elif "tab-page" in attrs.get("class", "").split():
                self.in_analysis = False
            if not self.in_analysis:
                return
            if attrs.get("id", "").startswith("science-"):
                self.sections.append((tag, attrs))
            if tag == "details":
                self.disclosures.append(attrs)

    layout = AnalysisSections()
    layout.feed((STATIC / "index.html").read_text())
    sections = {attrs["id"]: (tag, attrs) for tag, attrs in layout.sections}
    assert sections["science-baseline"][0] == "section"
    assert sections["science-baseline"][1]["aria-labelledby"] == "science-baseline-heading"
    assert list(sections).index("science-baseline") < list(sections).index("science-combined")
    assert len(layout.disclosures) >= 5
    assert all("open" not in attrs for attrs in layout.disclosures)


def test_internal_diagnostics_and_context_tracking_not_rendered():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    html = (STATIC / "index.html").read_text()
    for label in ("Methods and limitations", "Source stream receipts", "Reported gap intervals"):
        assert label not in script + html
    assert "Observed coverage" in script
    assert "Recorded gaps" in script
    for label in ("Environmental context", "Environmental response", "Record context"):
        assert label not in html
    assert "loadRegistry" not in (STATIC / "js/core/navigation.js").read_text()
    assert not re.search(r"fetch\s*\(", (STATIC / "js/views/context.js").read_text())


def test_baseline_cards_are_dialog_triggers_with_in_band_tooltips():
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.elements = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                self.elements[attrs["id"]] = tag, attrs

    layout = Elements()
    layout.feed((STATIC / "index.html").read_text())
    for kind in ("temp", "rh", "ah", "both"):
        tag, card = layout.elements["science-baseline-" + kind]
        assert tag == "button"
        assert card["aria-haspopup"] == "dialog"
        assert card["aria-controls"] == "science-baseline-drawer"
        tag, tip = layout.elements[card["aria-describedby"]]
        assert tip["role"] == "tooltip" and "hidden" in tip
    tag, drawer = layout.elements["science-baseline-drawer"]
    assert tag == "dialog" and "open" not in drawer
    assert drawer["aria-labelledby"] == "science-baseline-drawer-title"


def test_baseline_tooltips_and_drawer_keep_separate_scientific_semantics():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    tips = script.split("function baselineTip(", 1)[1].split("function periodLabel(", 1)[0]
    drawer = script.split("function renderBaselineDrawer(", 1)[1].split("function openBaselineDrawer(", 1)[0]
    assert "temperature_in_band_pct" in tips
    assert "absolute_humidity_in_band_pct" in tips
    assert "both_rooms_in_baseline_pct" in tips
    assert "mean_temperature_c" not in tips
    assert "mean_relative_humidity_pct" not in tips
    assert "mean_absolute_humidity_g_m3" not in tips
    assert "mean_temperature_c" in drawer
    assert "mean_relative_humidity_pct" in drawer
    assert "mean_absolute_humidity_g_m3" in drawer
    assert "fetch(" not in tips + drawer
    assert "drawer.showModal()" in script
    assert "if($('science-baseline-drawer').open)renderBaselineDrawer();" in script
