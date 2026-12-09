from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / 'src/rems/static'

def test_frontend_asset_graph():
    html = (STATIC / 'index.html').read_text()
    assert '<style>' not in html and '<script>' not in html
    assets = re.findall(r'(?:href|src)="/static/([^" ]+)"', html)
    assert 'js/app.js' in assets
    assert len([a for a in assets if a.endswith('.css')]) == 4
    for asset in assets:
        assert (STATIC / asset).is_file()
    for module in (STATIC / 'js').rglob('*.js'):
        for target in re.findall(r'from\s+[\'\"](\.[^\'\"]+)[\'\"]', module.read_text()):
            assert (module.parent / target).is_file()
