from datetime import datetime, timezone
import sqlite3
import pytest
from rems.environmental_context import Registry, ContextError, ContextConflict
from rems.app import create_app, init_db

UTC=timezone.utc
def dt(s):return datetime.fromisoformat(s)

@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path/'production.db',clock=lambda:dt('2026-12-25T15:00:00+10:00'))

def record(**kwargs):
    r=dict(kind='state',category='building',scope='Bedroom',subject='Thermal curtains',value='Installed',
           start='2026-11-20T14:40:00',end=None,precision='exact',end_precision=None,notes='')
    r.update(kwargs);return r

def test_utc_effective_time_and_audit(registry):
    first=registry.put(record())
    assert first['start_at']=='2026-11-20T04:40:00+00:00'
    assert first['recorded_at']=='2026-12-25T05:00:00+00:00'
    assert registry.query(24)['active'][0]['value']=='Installed'
    assert registry.at(dt('2026-11-19T15:00:00+10:00'))==[]
    assert registry.at(dt('2026-11-20T15:00:00+10:00'))[0]['value']=='Installed'

def test_states_supersede_without_rewriting_original(registry):
    a=registry.put(record())
    b=registry.put(record(value='Removed',start='2026-12-24T10:00:00'))
    assert [r['value'] for r in registry.query()['active']]==['Removed']
    rows=registry.records_for_window(dt('2026-12-23T00:00:00+10:00'),dt('2026-12-25T00:00:00+10:00'))
    assert len(rows)==2 and rows[0]['effective_end']==b['start_at']
    assert registry.revisions(a['record_id'])[0]['value']=='Installed'
    with pytest.raises(ContextConflict):registry.put(record(start='2026-12-24T10:00:00'))

def test_state_scope_and_subject_are_independent(registry):
    registry.put(record())
    registry.put(record(scope='Living Room',value='Not installed'))
    registry.put(record(subject='Window',value='Closed'))
    assert len(registry.query()['active'])==3

def test_date_precision_uncertainty(registry):
    old=registry.put(record(value='Not installed'))
    rec=registry.put(record(value='Installed',start='2026-12-20',precision='date'))
    assert rec['start_at']=='2026-12-19T14:00:00+00:00'
    assert rec['start_upper']=='2026-12-20T14:00:00+00:00'
    during=registry.at(dt('2026-12-20T12:00:00+10:00'))
    assert len(during)==2 and all(r['applicability']=='uncertain' for r in during)
    after=registry.at(dt('2026-12-21T00:00:00+10:00'))
    assert len(after)==1 and after[0]['value']=='Installed'

def test_ongoing_interval_then_close_and_event(registry):
    base=record(kind='interval',category='activity',subject='Cooking',value='Dinner',start='2026-12-25T13:30:00')
    a=registry.put(base)
    assert registry.query(24)['active'][0]['record_id']==a['record_id']
    assert registry.put({**base,'end':'2026-12-25T14:00:00','end_precision':'exact'},a['record_id'],1)['revision']==2
    registry.put(record(kind='event',category='network',subject='Mesh',value='Reconnected',start='2026-12-25T14:30:00'))
    assert not registry.query(24)['active']
    assert len(registry.query(24)['records'])==2

def test_revision_conflict_and_withdrawal_preserve_evidence(registry):
    a=registry.put(record())
    b=registry.put(record(value='Installed and adjusted'),a['record_id'],1)
    assert b['revision']==2
    with pytest.raises(ContextConflict):registry.put(record(),a['record_id'],1)
    registry.put(None,a['record_id'],2,void=True)
    assert not registry.query()['active']
    hist=registry.revisions(a['record_id'])
    assert [r['revision'] for r in hist]==[3,2,1] and hist[0]['voided'] and hist[-1]['value']=='Installed'

@pytest.mark.parametrize('change',[
    {'kind':'bad'},{'scope':'Unknown'},{'value':''},{'start':'2026-12-26T00:00:00'},
    {'start':'2026-12-20','precision':'exact'},
    {'kind':'interval','start':'2026-12-20','precision':'date'},
    {'kind':'interval','end':'2026-11-19T13:30:00','end_precision':'exact'},
    {'end':'2026-12-24T13:30:00','end_precision':'exact'},
    {'end_precision':'exact'},{'notes':'x'*1001}
])
def test_bad_records_rejected(registry,change):
    with pytest.raises(ContextError):registry.put(record(**change))

def test_import_atomic_and_idempotent(registry):
    entries=[dict(id='ENV-001',record=record())]
    with pytest.raises(ContextError):
        registry.import_documented(entries+[dict(id='bad',record=record(scope='bad'))])
    assert not registry.query()['records']
    assert registry.import_documented(entries)=={'inserted':1,'skipped':0}
    registry.put(record(value='corrected'), 'ENV-001',1)
    assert registry.import_documented(entries)=={'inserted':0,'skipped':1}
    assert registry.revisions('ENV-001')[0]['value']=='corrected'
    assert registry.revisions('ENV-001')[1]['source']=='documented'

def test_documented_import_without_external_files(registry):
    # Synthetic fixtures only: no dependency on a deployed data directory,
    # user investigation archives or actual apartment history.
    entries=[
        dict(id='fixture-1',record=record(subject='Fixture envelope A')),
        dict(id='fixture-2',record=record(scope='Living Room',subject='Fixture envelope B')),
        dict(id='fixture-3',record=record(scope='Living Room',subject='Fixture envelope C')),
        dict(id='fixture-4',record=record(category='equipment',subject='Fixture setting',value='A',
                                        start='2026-12-16T22:28:33',precision='approximate')),
        dict(id='fixture-5',record=record(category='equipment',subject='Fixture setting',value='B',
                                        start='2026-12-20',precision='date')),
        dict(id='fixture-6',record=record(kind='event',category='network',scope='Apartment',
                                        subject='Fixture network',value='Changed',start='2026-12-17',precision='date')),
    ]
    assert registry.import_documented(entries)=={'inserted':6,'skipped':0}
    assert registry.import_documented(entries)=={'inserted':0,'skipped':6}
    assert len(registry.query(2160)['records'])==6
    assert len(registry.query()['active'])==4

@pytest.mark.parametrize('repo',['legacy','compact'])
def test_retired_api_preserves_archive_and_measurements(tmp_path,repo):
    path=tmp_path/'db'
    if repo=='compact':
        from rems.compact_schema import initialize
        with sqlite3.connect(path) as db:initialize(db)
    init_db(path,repo)
    config={'devices':[{'id':'sensor','label':'Sensor','room':'Bedroom','type':'shelly_ht_gen3','enabled':True}],
            'commands_enabled':False,'commands':{'trusted_client_ips':['10.0.2.1']},'timezone':'Pacific/Saipan'}
    app=create_app(config,path)
    client=app.test_client(); url='/api/environmental-context'; headers={'Origin':'http://localhost'}
    data=dict(action='create',record=record())
    assert 'environmental_context' not in app.extensions
    assert client.get(url).status_code==410
    assert client.post(url,json=data,headers=headers).status_code==410
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='environmental_context'").fetchone()
    # Simulate pre-existing archive with one historical revision.
    registry=Registry(path,clock=lambda:dt('2026-12-25T15:00:00+10:00'))
    archived=registry.put(record())
    with sqlite3.connect(path) as db:
        before=db.execute('SELECT * FROM environmental_context').fetchall()
    for payload in (data,dict(action='revise',record_id=archived['record_id'],revision=1,record=record(value='Changed')),
                    dict(action='withdraw',record_id=archived['record_id'],revision=1)):
        assert client.post(url,json=payload,headers=headers,environ_overrides={'REMOTE_ADDR':'10.0.2.1'}).status_code==410
    assert client.get(url+'?record_id='+archived['record_id']).status_code==410
    table='samples' if repo=='legacy' else 'observations'
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT * FROM environmental_context').fetchall()==before
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==0


def test_withdrawn_remains_visible_in_audit_not_context(registry):
    row=registry.put(record())
    registry.put(None,row['record_id'],1,void=True)
    result=registry.query(24)
    assert not result['records'] and not result['active']
    assert result['withdrawn'][0]['record_id']==row['record_id']
    assert result['withdrawn'][0]['voided']


def test_approximate_successor_preserves_end_precision(registry):
    registry.put(record())
    registry.put(record(value='Changed',start='2026-12-24T12:00:00',precision='approximate'))
    rows=registry.records_for_window(dt('2026-12-23T00:00:00+10:00'),dt('2026-12-25T00:00:00+10:00'))
    assert rows[0]['effective_end_precision']=='approximate'


def test_retired_cli_blocks_import_and_reads_archive_without_writing(tmp_path,monkeypatch,capsys):
    from rems.environmental_context import main
    import json
    path=tmp_path/'archive.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE preserved(id INTEGER)')
    config=tmp_path/'config.json';config.write_text('{"devices":[]}')
    base=['environmental_context','--db',str(path),'--config',str(config)]
    monkeypatch.setattr('sys.argv',base+['import','nonexistent.json'])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code==2
    monkeypatch.setattr('sys.argv',base+['status'])
    main()
    result=json.loads(capsys.readouterr().out)
    assert result=={'status':'retired','records':[]}
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='environmental_context'").fetchone()
