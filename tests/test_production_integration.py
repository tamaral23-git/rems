"""Isolated application validation; no network, hardware or production writes."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from time import perf_counter
from contextlib import closing
import pytest
from rems import app, production_repository as repo, compact_repository, measurement_repository
from rems.adapters.mqtt import save_measurements
from rems.compact_migration import migrate
from rems.application_equivalence import compare

STAMP = '2026-11-29T00:00:00+00:00'
DEVICE = dict(id='d', room='room', label='Sensor', type='shelly_ht_gen3', enabled=True)
CONFIG = dict(devices=[DEVICE], frigidaire=dict(id='f', room='room', label='Dehumidifier', enabled=True, type='frigidaire_cloud'))


def initialize(path, backend):
    app.init_db(path, backend)
    for init in (app.init_health_events, app.init_network_db, app.init_notifications, app.init_delivery):
        init(path)


def test_production_api_equivalence(tmp_path):
    path = tmp_path/'legacy.db'
    initialize(path, 'legacy')
    save_measurements(path, DEVICE, [('temperature_c',28,'C'), ('humidity_pct',65,'%')], STAMP)
    result = compare(path, CONFIG, production_dispatch=True)
    assert result['status'] == 'passed', result
    assert len(result['checks']) >= 30


@pytest.mark.parametrize('backend', ['legacy','compact'])
def test_concurrent_application_and_restart(tmp_path, monkeypatch, backend):
    path = tmp_path/'legacy.db'
    initialize(path, 'legacy')
    if backend == 'compact':
        candidate = tmp_path/'compact.db'
        migrate(path, candidate)
        path = candidate
    initialize(path, backend)
    monkeypatch.setattr(app,'read_device',lambda d:[('temperature_c',28,'C')])
    monkeypatch.setattr(app,'read_frigidaire',lambda d:([('humidity_pct',65,'%')],{'mode':'dry'}))
    def collect():
        for _ in range(20):
            app.collect_once(CONFIG,path)
            app.collect_frigidaire_once(CONFIG,path)
    def mqtt():
        for _ in range(20):
            save_measurements(path, DEVICE,[('humidity_pct',70,'%')])
    def dashboard():
        client = app.create_app(CONFIG,path).test_client()
        for _ in range(20):
            for endpoint in ('status','reporting-health','environmental-analytics','history?device_id=d&metric=temperature_c&hours=24'):
                assert client.get('/api/'+endpoint).status_code == 200, endpoint
    def monitor():
        for _ in range(20):
            app.record_reporting_transitions(path,CONFIG)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fn) for fn in (collect,mqtt,dashboard,monitor)]
        for f in futures:
            f.result(timeout=120)
    table = 'observations' if backend == 'compact' else 'samples'
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 60
        assert db.execute('SELECT count(*) FROM frigidaire_state_transitions').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM device_health WHERE error IS NOT NULL').fetchone()[0] == 0
        assert db.execute('PRAGMA quick_check').fetchall() == [('ok',)]
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        # Force a failure after measurement insertion but before state persistence.
        db.execute("CREATE TRIGGER reject_state BEFORE INSERT ON device_states BEGIN SELECT RAISE(ABORT,'test failure'); END")
        db.commit()
    app.collect_frigidaire_once(CONFIG,path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 60
        assert db.execute("SELECT error FROM device_health WHERE device_id='f'").fetchone()[0]
        db.execute('DROP TRIGGER reject_state')
        db.commit()
    initialize(path,backend)
    app.collect_frigidaire_once(CONFIG,path)
    assert app.create_app(CONFIG,path).test_client().get('/api/storage-status').json['repository'] == backend
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 61
        assert db.execute('SELECT count(*) FROM frigidaire_state_transitions').fetchone()[0] == 1
        assert db.execute("SELECT error FROM device_health WHERE device_id='f'").fetchone()[0] is None


@pytest.mark.parametrize('backend', ['legacy','compact'])
def test_dispatch_overhead(tmp_path, backend):
    path = tmp_path/'legacy.db'
    initialize(path,'legacy')
    save_measurements(path, DEVICE,[('temperature_c',28,'C')],STAMP)
    if backend == 'compact':
        candidate = tmp_path/'compact.db'
        migrate(path,candidate)
        path = candidate
    direct = compact_repository if backend == 'compact' else measurement_repository
    with closing(sqlite3.connect(path)) as db:
        assert repo.latest_by_stream(db) == direct.latest_by_stream(db)
        timings = {}
        for label, module in [('direct',direct),('dispatch',repo)]:
            start = perf_counter()
            for _ in range(1000):
                module.latest_by_stream(db)
            timings[label] = (perf_counter()-start)*1000/1000
        print(f'{backend}: mean ms/call {timings}; delta={timings["dispatch"]-timings["direct"]:.6f}')
