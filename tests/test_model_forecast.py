"""Prospective collector regression using a deliberately simulated clock only."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3

import pytest

from rems import model_forecast as s, model_adaptive as a, model_conditions as c, model_multivariable as m
from test_frigidaire_analysis import START, MIN, source, obs
from test_joint_analysis import config_with_fans
from rems.compact_repository import insert_many

H=m.HOUR


@pytest.fixture
def case():
    root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
    root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='test-shadow-',dir=root) as name:
        p,cfg=source(Path(name)); cfg=config_with_fans(cfg)
        ledger=Path(name)/'shadow.sqlite3'
        # Existing fixture includes valid paired streams after START, and
        # future rows intentionally inserted in this synthetic source to check
        # causal filtering. No test forecast is published to a live ledger.
        with sqlite3.connect(p) as db:
            for at in range(START-H,START+5*H+MIN,5*MIN):
                for dev in ('lv','br'):
                    obs(db,dev,'temperature_c',28.1,'C',at,'mqtt')
                    obs(db,dev,'relative_humidity_pct',62,'%',at,'mqtt')
        with closing(s.open_ledger(ledger,s.path_identity(p))) as db:
            yield p,cfg,ledger,db


def seed_revision(p,cfg,db,cutoff=START):
    spec,reader,*_=s.read_source(p,cfg,cutoff-H,cutoff+MIN,s.LIVE_ROWS)
    sel=a.select([[],[],[]])
    banks={n:{'model':None,'count':0} for n in c.SPECS}
    snapshot={'room_pairing':s.pairing.METHOD,'source_rows':reader.rows,'baseline':spec['baseline'],'objective_revision':spec.get('objective_revision'),'rooms':{
        r:{'historical_issues':0,'sensor':s.room_streams(spec,reader,r),
           'horizons':{str(h):{'bank':banks,'selection':sel,'calibration':a.calibration([])}
                       for h in c.HORIZONS}}
        for r in m.ROOMS}}
    with db:
        db.execute('INSERT INTO revision VALUES(?,?,?,?,?)',
                   ('test-revision',cutoff,cutoff,s.spec_hash(spec),s.pack(snapshot)))
    return s.latest_revision(db)


def test_issue_is_prospective_and_idempotent(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    before=sha256(p.read_bytes()).digest()
    now=START+6*MIN
    clock=lambda:now
    assert s.issue(db,p,cfg,rev,clock)==8
    assert s.issue(db,p,cfg,rev,clock)==0
    rows=db.execute('SELECT * FROM issue ORDER BY room').fetchall()
    assert len(rows)==2
    for r in rows:
        evid=s.unpack(r['evidence'])
        assert r['issued_ms']==now and r['asof_ms']==now
        assert evid['initial_pair']['available']<=now
        assert evid['start_ms']>=START
        for f in db.execute('SELECT * FROM forecast WHERE issue_id=?',(r['id'],)):
            assert f['due_ms']==now+f['horizon']*MIN
            assert f['close_ms']==f['due_ms']+c.TOL+s.GRACE
            pred=json.loads(f['prediction'])
            assert set(pred['predictions'])=={'persistence',*a.POLICIES}
            assert pred['predictions']['persistence']==evid['initial']
            assert all(x['effective']=='persistence' for z in pred['routes'].values() for x in z)
            assert 'actual' not in pred
    assert sha256(p.read_bytes()).digest()==before


def test_late_start_no_backfill_or_stale_model(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    assert s.issue(db,p,cfg,rev,lambda:START+20*MIN)==0
    assert db.execute('SELECT COUNT(*) FROM forecast').fetchone()[0]==0
    assert s.issue(db,p,cfg,rev,lambda:START+27*H+MIN)==0
    assert s.issue(db,p,cfg,rev,lambda:START-MIN)==0


def test_publish_time_is_not_feature_time(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    times=iter([START+6*MIN,START+6*MIN+1000])
    assert s.issue(db,p,cfg,rev,lambda:next(times))==8
    r=db.execute('SELECT * FROM issue LIMIT 1').fetchone()
    assert r['issued_ms']-r['asof_ms']==1000
    f=db.execute('SELECT * FROM forecast WHERE horizon=30 LIMIT 1').fetchone()
    assert f['due_ms']==r['issued_ms']+30*MIN


def test_delayed_publication_rejected(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    times=iter([START+6*MIN,START+6*MIN+s.MAX_DELAY+1])
    assert s.issue(db,p,cfg,rev,lambda:next(times))==0


def test_outcome_waits_for_full_cutoff_and_is_immutable(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    now=START+6*MIN
    s.issue(db,p,cfg,rev,lambda:now)
    expected=now+30*MIN+c.TOL+s.GRACE
    assert not s.score(db,p,cfg,lambda:expected-1)
    # A correction for an eligible target arrives after the frozen
    # evaluation cutoff. It must not alter the score even if scoring is late.
    with sqlite3.connect(p) as raw:
        for dev in ('lv','br'):
            at=m.stamp(START+35*MIN)
            later=m.stamp(expected+MIN)
            insert_many(raw,[(dev,'Bedroom' if dev=='br' else 'Living Room',
                              'temperature_c',39.,'C',at,later,'mqtt','ok')])
    assert s.score(db,p,cfg,lambda:expected+2*MIN)=={'qualified':2}
    assert not s.score(db,p,cfg,lambda:expected+3*MIN)
    for r in db.execute('SELECT * FROM outcome'):
        detail=json.loads(r['detail'])
        assert detail['actual'][0]==pytest.approx(28.1)
        assert detail['target_label_cutoff_ms']==expected
    with pytest.raises(sqlite3.IntegrityError,match='append-only'):
        db.execute("UPDATE outcome SET status='expired'")
    db.rollback()
    with pytest.raises(sqlite3.IntegrityError,match='append-only'):
        db.execute('DELETE FROM forecast')
    db.rollback()
    status=s.summary(db,24,lambda:expected+3*MIN)
    assert status['outcome_counts']=={'qualified':2,'pending':6}
    assert len(status['metrics'])==8
    assert all(x['qualified']==1 and x['learned']==0 for x in status['metrics'])


def test_no_target_is_final_and_old_pending_expires(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    now=START+H+MIN
    assert s.issue(db,p,cfg,rev,lambda:now)==8
    # 240-min target goes past the synthetic source ending at START+5H.
    result=s.score(db,p,cfg,lambda:now+4*H+c.TOL+s.GRACE)
    # Earlier matching observation within tolerance still qualifies.
    assert sum(result.values())==8
    assert result.get('qualified',0)>=6
    assert s.issue(db,p,cfg,rev,lambda:START+2*H+MIN)==8
    result=s.score(db,p,cfg,lambda:START+2*H+MIN+4*H+c.TOL+s.GRACE+s.MAX_CATCHUP+1)
    assert result=={'expired':8}


def test_gap_and_missing_target(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    now=START+4*H+MIN
    assert s.issue(db,p,cfg,rev,lambda:now)==8
    result=s.score(db,p,cfg,lambda:now+4*H+c.TOL+s.GRACE)
    assert result=={'qualified':4,'unavailable':4}
    assert {json.loads(r[0])['reason'] for r in db.execute("SELECT detail FROM outcome WHERE status='unavailable'")}=={'no_target'}


def test_mapping_and_baseline_revision_guard(case):
    p,cfg,_,db=case
    rev=seed_revision(p,cfg,db)
    cfg['joint_analysis']={'baseline':{'temperature_c':[27.,28.]}}
    assert s.issue(db,p,cfg,rev,lambda:START+6*MIN)==0


def test_ledger_path_identity_and_nonledger_guard(case):
    p,cfg,ledger,db=case
    with pytest.raises(ValueError,match='separate'):
        s.verify_paths(p,p)
    before=sha256(p.read_bytes()).digest()
    with pytest.raises(ValueError,match='Not a supported'):
        s.open_ledger(p,s.path_identity(p))
    assert sha256(p.read_bytes()).digest()==before
    with pytest.raises(ValueError,match='identity mismatch'):
        s.open_ledger(ledger,'other-source',readonly=True)


def test_training_revision_uses_only_prior_labels(case):
    p,cfg,_,db=case
    before=sha256(p.read_bytes()).digest()
    r=s.train_revision(p,cfg,START+H)
    assert r['cutoff_ms']==START+H and r['source_rows']>0
    for room in r['rooms'].values():
        assert room['historical_issues']>=1
        for h in room['horizons'].values():
            assert all(x['asof_ms']<r['cutoff_ms'] for x in h['partitions'])
            assert h['selection']['global']['temperature_c']['selected']=='persistence'
    assert sha256(p.read_bytes()).digest()==before
