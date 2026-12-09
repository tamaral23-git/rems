from datetime import datetime, timedelta, timezone
from rems.environmental_response import _consolidate_candidates, _rebound_candidates


def _candidate(minute, drop=0.5, rise=0.3):
    base=datetime(2026,11,21,tzinfo=timezone.utc)
    iso=lambda m:(base+timedelta(minutes=m)).isoformat(timespec='seconds')
    return {'pre_drop_at':iso(minute-20),'minimum_at':iso(minute),
            'recovery_observed_at':iso(minute+20),'observed_drop_c':drop,
            'observed_rebound_c':rise,'rebound_elapsed_minutes':20,
            'observed_rebound_c_per_hour':rise*3,
            'interpretation':'candidate_only_not_attributed_to_ac'}


def test_overlapping_candidates_consolidated_with_audit_bounds():
    result=_consolidate_candidates([_candidate(10),_candidate(16,.7,.4),_candidate(22)])
    assert len(result)==1
    assert result[0]['candidate_count']==3
    assert result[0]['observed_drop_c']==.7
    assert result[0]['cause']=='unknown'
    assert result[0]['recovery_status']=='partial_observed'
    assert result[0]['candidate_minimum_first_at'].endswith('00:10:00+00:00')


def test_separate_episodes_and_full_recovery():
    result=_consolidate_candidates([_candidate(10),_candidate(70,.5,.6)])
    assert len(result)==2
    assert result[1]['recovery_status']=='observed_to_pre_drop_level'
    assert _rebound_candidates([])==[]


def test_annotation_filter_and_no_causal_claim(tmp_path):
    import sqlite3, json
    from rems.app import init_db
    from rems.environmental_response import environmental_response
    db=tmp_path/'events.db';init_db(db)
    now=datetime(2026,11,21,6,tzinfo=timezone.utc)
    with sqlite3.connect(db) as conn:
        conn.execute('INSERT INTO annotations(created_at,category,note) VALUES (?,?,?)',
                     (now.isoformat(),'environment_event',json.dumps({'at':'2026-11-21T05:00:00+00:00','room':'Living Room','event_type':'ac_run','detail':'under 5 min'})))
        conn.execute('INSERT INTO annotations(created_at,category,note) VALUES (?,?,?)',
                     (now.isoformat(),'environment_event','not json'))
    result=environmental_response(db,{'devices':[]},24,now)
    assert len(result['event_annotations'])==1
    assert result['event_annotations'][0]['causality']=='not_established'
