import sqlite3
import pytest
from rems.observation_handlers import Handler, ObservationHandlers, project
from rems.adapters.mqtt import parse_measurements


def test_duplicate():
    h = Handler('x', 'poll', lambda: None)
    with pytest.raises(ValueError, match='Duplicate'):
        ObservationHandlers([h, h])


def test_unknown_and_wrong_mode():
    registry = ObservationHandlers([Handler('x', 'poll', lambda: None)])
    for kind, mode in [('y', 'poll'), ('x', 'passive')]:
        with pytest.raises(ValueError, match='Unsupported'):
            registry.invoke(kind, mode)


def test_invalid():
    with pytest.raises(ValueError):
        ObservationHandlers([Handler('x', 'poll', None)])


def test_passive():
    device = {'id':'d', 'room':'r'}
    registry = ObservationHandlers([Handler('mqtt', 'passive', parse_measurements)])
    assert registry.invoke('mqtt', 'passive', 'd/status/temperature:0', '{"tC":28}', {'d':device}) == (device, [('temperature_c',28.0,'C')])


@pytest.mark.parametrize('architecture', ['legacy','compact'])
def test_simulated_controller(tmp_path, architecture, monkeypatch):
    from rems import app
    from rems.compact_migration import migrate
    path = tmp_path/'legacy.db'
    app.init_db(path)
    if architecture == 'compact':
        target = tmp_path/'compact.db'
        migrate(path, target)
        path = target
        app.init_db(path, 'compact')
    stamp = '2026-12-13T00:00:00+00:00'
    monkeypatch.setattr(app, 'utc_now', lambda: stamp)
    device = dict(id='sim', room='lab', type='simulated', enabled=True)
    registry = ObservationHandlers([Handler('simulated', 'poll', lambda d: [('temperature_c', 28, 'C')])])
    app.collect_once({'devices':[device]}, path, handlers=registry)
    with sqlite3.connect(path) as db:
        assert app.measurements_repo.latest_by_stream(db)[0][4] == 28
        assert db.execute('SELECT last_success,error FROM device_health').fetchone() == (stamp,None)
