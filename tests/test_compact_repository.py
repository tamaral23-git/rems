import sqlite3
from rems import compact_repository as compact, measurement_repository as legacy
from rems.compact_migration import migrate


def test_all_compact_reads(tmp_path):
    source = tmp_path / 'legacy.db'
    target = tmp_path / 'compact.db'
    old = sqlite3.connect(source)
    old.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY, device_id TEXT, room TEXT, metric TEXT, value REAL, unit TEXT, observed_at TEXT, received_at TEXT, source TEXT, quality TEXT)')
    old.execute('CREATE INDEX samples_query ON samples(device_id,metric,observed_at)')
    a='2026-11-26T00:00:00+00:00'; b='2026-11-26T00:00:00.001+00:00'; c='2026-11-26T00:01:00+00:00'
    for metric in ('energy_wh_counter','power_w','switch_output','temperature_c'):
        for i,t in enumerate((c,a,b,a)):
            legacy.insert_many(old,[('d','r' if i<2 else 'r2',metric,i,'u',t,c if i<2 else b,'mqtt' if i<2 else 'poll','ok' if i<3 else 'suspect')])
    old.commit()
    migrate(source,target)
    new=sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)
    calls={'latest_by_stream':(), 'history':('d','power_w',b), 'energy_counter_history':('d',a,c), 'latest_environment_observation':('d','temperature_c'), 'environment_history':('d','temperature_c',b,c), 'meter_observations':('d',b), 'relay_history':('d',b), 'latest_relay':('d',), 'recovery_counter_values':('d',b,c), 'latest_reception_by_device':(), 'latest_meter_reception':('d',)}
    try:
        for factory in (None,sqlite3.Row):
            old.row_factory=new.row_factory=factory
            for name,args in calls.items():
                for actual_args in (args,tuple('missing' if x=='d' else x for x in args),
                                    tuple(a if x==b else x for x in args),
                                    tuple(b if x==a else x for x in args),
                                    tuple('2026-11-26T00:00:00.000+00:00' if x==b else x for x in args)):
                    x=getattr(legacy,name)(old,*actual_args); y=getattr(compact,name)(new,*actual_args)
                    assert x==y, (name,x,y)
        assert not new.in_transaction
    finally:
        old.close(); new.close()
