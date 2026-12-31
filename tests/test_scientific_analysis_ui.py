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
        "science-hours", "science-warnings", "science-combined", "science-equipment", "science-comparison",
        "science-runs-panel", "science-quality", "science-run-drawer",
        "science-run-source", "science-comparison-mode", "science-cycle-mode",
    ):
        assert layout.ids[name] == "tab-analysis"
    assert layout.tabs["analysis"] == "false"
    for name in ("baseline-hours", "science-baseline", "science-baseline-drawer",
                 "outdoor-conditions", "outdoor-temp", "outdoor-rh", "outdoor-ah"):
        assert layout.ids[name] == "tab-overview"
    assert "science-refresh" not in layout.ids
    assert "science-joint-status" not in layout.ids
    assert "science-frig-status" not in layout.ids
    assert "context-registry" not in layout.ids
    assert "response-details" not in layout.ids


def test_scientific_requests_read_only_cached_reports():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    assert set(re.findall(r"/api/[a-z-]+", script)) == {
        "/api/joint-analysis", "/api/frigidaire-analysis", "/api/environmental-objectives",
    }
    # The scientific requests remain read-only, with exactly one explicit
    # operator-initiated objective revision POST (not a device command).
    save=script.split("async function saveObjective(",1)[1].split("async function reloadObjective(",1)[0]
    assert "method:'POST'" in save and "/api/environmental-objectives" in save
    assert script.count("method:")==1
    assert "expected_revision:edit.id" in save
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
    assert "science-baseline" not in sections
    html = (STATIC / "index.html").read_text()
    assert html.index('id="zone-summaries"') < html.index('id="outdoor-conditions"') < html.index('id="science-baseline"') < html.index('id="zone-panels"')
    assert '<section class="panel science-panel" id="science-baseline" aria-labelledby="science-baseline-heading">' in html
    assert len(layout.disclosures) >= 2  # comparison disclosures; other sections are dialogs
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


def test_overview_and_analysis_have_independent_read_only_snapshot_lifecycles():
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    refresh = (STATIC / "js/core/refresh.js").read_text()
    outdoor = (STATIC / "js/views/outdoor-overview.js").read_text()
    assert "let baselineState={},baselineHours=24" in script
    assert "selectedHours=24" in script
    assert "readJoint(requested" in script
    assert "if(generation!==baselineEpoch)return" in script
    assert "if(entry?.pending)return entry.pending" in script
    assert "if($('tab-overview').hidden||document.hidden)return" in script
    assert "loadOverviewBaseline({automatic:true})" in refresh
    assert "loadOutdoorOverview({automatic:true})" in refresh
    assert "/api/outdoor-environment?hours=24" in outdoor
    assert "last.latest_observation" in outdoor
    assert "age>5400" in outdoor
    assert "baseline" not in outdoor
    assert "method:" not in outdoor
    assert "renderWarnings()" in script
    assert "p.hidden=!p.childElementCount" in script
    assert "Observation window" in script and "Generated" in script


def test_outdoor_card_reuses_operational_hover_popup():
    outdoor = (STATIC / "js/views/outdoor-overview.js").read_text()
    workspace = (STATIC / "js/views/workspace.js").read_text()
    html = (STATIC / "index.html").read_text()
    assert "import {probe,hideProbe} from './workspace.js'" in outdoor
    assert "probe(anchor,'Outdoor Conditions · PGSN',outdoorProbeRows())" in outdoor
    assert "card.addEventListener('pointerenter',show)" in outdoor
    assert "card.addEventListener('pointerleave',hideProbe)" in outdoor
    assert "card.addEventListener('focus',show)" in outdoor
    assert "card.addEventListener('blur',hideProbe)" in outdoor
    assert ".title=" not in outdoor
    assert "export function probe(e,label,values)" in workspace
    assert "export function hideProbe()" in workspace
    assert 'id="outdoor-conditions" class="zone-card outdoor-zone" aria-labelledby="outdoor-heading" tabindex="0"' in html
    assert "['Wind gust',value(sample?.wind_gust_mps,1,'m/s')]" in outdoor


def test_behavior_uses_cached_joint_report_and_stays_in_analysis():
    from test_analysis_ui_layout import DashboardLayout
    layout = DashboardLayout()
    html = (STATIC / "index.html").read_text()
    layout.feed(html)
    for name in ("science-behavior", "science-response-summary", "science-response-content",
                 "science-response-drawer", "science-response-change-hours",
                 "science-behavior-open", "science-response-today-values",
                 "science-room-living_room", "science-room-bedroom",
                 "science-room-tip-living_room", "science-room-tip-bedroom"):
        assert layout.ids[name] == "tab-analysis"
    assert '<section id="science-behavior"' in html
    assert html.index('id="science-behavior"') < html.index('id="science-combined"')
    assert 'id="science-response-room"' not in html
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    behavior = script.split("// E4.3 environmental card",1)[1].split("function renderSource",1)[0]
    assert "sourceState.joint.report?.environmental_response" in behavior
    assert "fetch(" not in behavior
    assert "Candidate response shift" in behavior
    assert "No qualifying shift detected" in behavior
    assert "not" in behavior and "causality" in behavior


def test_room_cards_are_accessible_and_change_period_is_independent():
    from html.parser import HTMLParser
    class IDs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.elements = {}
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                self.elements[attrs["id"]] = tag, attrs
    layout = IDs()
    html = (STATIC / "index.html").read_text()
    layout.feed(html)
    for role in ("living_room", "bedroom"):
        tag, card = layout.elements["science-room-" + role]
        assert tag == "button" and card["aria-haspopup"] == "dialog"
        assert card["aria-controls"] == "science-response-drawer"
        tag, tip = layout.elements[card["aria-describedby"]]
        assert tip["role"] == "tooltip" and "hidden" in tip
    tag, drawer = layout.elements["science-response-drawer"]
    assert tag == "dialog" and "open" not in drawer
    assert drawer["aria-labelledby"] == "science-response-title"
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    change = script.split("async function loadResponseChange(",1)[1].split("function renderResponseDetails",1)[0]
    assert "readJoint(requested)" in change
    assert "generation!==changeEpoch" in change
    assert "requested===selectedHours&&sourceState.joint.report" in change
    assert "selectedHours=" not in change
    assert "changeHours=selectedHours===672?672:168" in script
    assert "previouslyOpen.has" in script


def test_environment_card_today_and_room_details_are_separate():
    html = (STATIC / "index.html").read_text()
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    assert 'id="science-behavior-open"' in html
    assert 'class="science-room-icon resource-icon"' in html
    assert "Today's environmental response comparison" in html
    daily = script.split("function renderDailyResponseCard()",1)[1].split("function renderBehavior()",1)[0]
    assert ".find(x=>x.date===today)" in daily
    assert "responseDayKey()" in daily
    assert "No qualifying observations today" in daily
    assert "timeZone:'Pacific/Saipan'" in script
    tooltip = script.split("function renderResponseTip(",1)[1].split("function showResponseTip(",1)[0]
    assert "responseRows(r).slice(0,3)" in tooltip
    drawer = script.split("function renderResponseDetails()",1)[1].split("function renderEnvironmentResponse(",1)[0]
    assert "detail.hidden=Boolean(responseRole)" in drawer
    assert "if(!responseRole){renderEnvironmentResponse(detail);return}" in drawer
    assert "Recovery performance" not in drawer
    env = script.split("function renderEnvironmentResponse(",1)[1].split("function openResponseDrawer(",1)[0]
    for label in ("Recovery performance", "Recent observed episodes", "Response by measured operation", "Daily response comparison"):
        assert f"sub(detail,'{label}')" in env
    assert "sub(recovery," not in env
    assert "rooms.flatMap" in env and "must not be summed" in env
    assert "if(role)loadResponseChange()" in script
    assert "focus({preventScroll:true});drawer.scrollTop=0" in script


def test_environment_card_has_two_median_values_per_room_and_full_hover():
    html = (STATIC / "index.html").read_text()
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    card = html.split('<section id="science-behavior"',1)[1].split('<section id="science-card-combined"',1)[0]
    assert card.count('class="science-today-reading"') == 4
    assert 'science-room-arrow' not in card
    css = (STATIC / "css/analysis.css").read_text()
    columns = css.split(".science-today-columns{",1)[1].split("}",1)[0]
    assert "border-top:1px solid #405268" in columns
    assert "padding-top:10px" in columns
    assert card.count('class="science-today-room"') == 2
    assert 'aria-describedby="science-today-tip"' in card
    assert 'id="science-today-tip" class="science-room-tip" role="tooltip" hidden' in card
    for role in ("living_room","bedroom"):
        assert f'id="science-today-temp-{role}"' in card
        assert f'id="science-today-ah-{role}"' in card
        assert f'data-response-room="{role}"' in card
    daily = script.split("function renderDailyResponseCard()",1)[1].split("function renderBehavior()",1)[0]
    assert "signed(rows[i]?.median_temperature_rate_c_h,'°C/h')" in daily
    assert "signed(rows[i]?.median_moisture_rate_g_m3_h,'g/m³/h')" in daily
    assert "Qualified windows" in daily and "Low variation" in daily
    assert "showDailyResponseTip" in script
    assert "if(RESPONSE_ROOMS.includes(role))showResponseTip(role,e);else showDailyResponseTip(e)" in script

def test_six_analysis_cards_and_modal_drawers():
    from html.parser import HTMLParser
    class IDs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.elements = {}
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                self.elements[attrs["id"]] = tag, attrs
    layout = IDs()
    layout.feed((STATIC / "index.html").read_text())
    assert layout.elements["science-card-grid"][0] == "div"
    for key, panel in (("combined", "science-combined"), ("equipment", "science-equipment"),
                       ("comparison", "science-comparison"), ("runs", "science-runs-panel"),
                       ("quality", "science-quality")):
        assert layout.elements["science-card-" + key][0] == "section"
        tag, trigger = layout.elements["science-card-" + key + "-open"]
        assert tag == "button" and trigger["aria-controls"] == panel
        assert trigger["aria-haspopup"] == "dialog"
        tag, tooltip = layout.elements[trigger["aria-describedby"]]
        assert tooltip["role"] == "tooltip" and "hidden" in tooltip
        tag, dialog = layout.elements[panel]
        assert tag == "dialog" and "open" not in dialog
    for role in ("living_room", "bedroom", "frigidaire"):
        tag, trigger = layout.elements["science-equipment-" + role]
        assert tag == "button" and trigger["data-equipment-role"] == role
        assert trigger["aria-controls"] == "science-equipment"
    assert layout.elements["science-run-drawer"][0] == "dialog"
    script = (STATIC / "js/views/scientific-analysis.js").read_text()
    cards = script.split("// Compact analysis cards:", 1)[1].split("function renderSource", 1)[0]
    assert "fetch(" not in cards
    assert "drawer.showModal()" in cards
    assert "if(key==='runs'&&!runLoading)loadRuns(runOffset)" in cards
    assert "applyEquipmentFilter()" in cards
    assert "data(source)?.coverage?.coverage_pct" in cards
    assert "run_count" in cards
    assert "Reports overlap; do not add these counts" in cards
