"""Bounded observation-only dashboard projection of the prospective ledger."""
from hashlib import sha256
from pathlib import Path
import json
import pytest
from rems import app, forecast_analysis as view, model_forecast as f
from test_model_forecast import case, seed_revision
from test_frigidaire_analysis import START, MIN

NOW = START + 6*MIN


def populated(case, monkeypatch):
    p,cfg,ledger,db=case
    rev=seed_revision(p,cfg,db)
    assert f.issue(db,p,cfg,rev,lambda:NOW)==8
    monkeypatch.setattr(f,'default_ledger',lambda root:ledger)
    return p,cfg,ledger,db


def dig(p):
    return sha256(p.read_bytes()).digest()


def test_empty_ledger_never_created(case,monkeypatch):
    p,cfg,ledger,db=case
    missing=ledger.with_name('missing.sqlite3')
    monkeypatch.setattr(f,'default_ledger',lambda root:missing)
    report=view.read_report(ledger.parent,p,24,clock=lambda:NOW)
    assert report['status']=='pending' and report['latest']=={} and not missing.exists()


def test_latest_issue_and_pending_data_are_read_only(case,monkeypatch):
    p,cfg,ledger,db=populated(case,monkeypatch)
    before=(dig(p),dig(ledger))
    monkeypatch.setattr(f,'read_source',lambda *a,**k:pytest.fail('source scan'))
    report=view.read_report(ledger.parent,p,24,clock=lambda:NOW)
    assert report['authority']=='observation_only'
    assert report['counts']=={'pending':8,'qualified':0,'unavailable':0,'expired':0}
    assert not report['metrics'] and not report['daily']
    for room,r in report['latest'].items():
        assert r['issued_ms']==NOW and r['initial_ms']<=NOW
        assert r['revision']['id']=='test-revision'
        assert r['revision']['ah_reference'][0]<r['revision']['ah_reference'][1]
        assert [x['horizon_minutes'] for x in r['forecasts']]==[30,60,120,240]
        assert all(x['actual'] is None and x['status']=='pending' for x in r['forecasts'])
    assert before==(dig(p),dig(ledger))


def test_only_matching_qualified_targets_scored(case,monkeypatch):
    p,cfg,ledger,db=populated(case,monkeypatch)
    results=f.score(db,p,cfg,lambda:NOW+5*60*MIN)
    assert results['qualified']>0
    before=(dig(p),dig(ledger))
    asof=NOW+5*60*MIN
    report=view.read_report(ledger.parent,p,24,clock=lambda:asof)
    reference=f.summary(db,24,clock=lambda:asof)
    assert report['counts']['qualified']==reference['outcome_counts']['qualified']
    assert sum(report['counts'].values())==8
    assert report['metrics']
    for expected in reference['metrics']:
        row=next(x for x in report['metrics'] if all(x[k]==expected[k] for k in ('room','horizon_minutes','metric','policy')))
        for k,v in expected.items():
            if isinstance(v,float):assert row[k]==pytest.approx(v)
            else:assert row[k]==v
        assert sum(row['effective_models'].values())==row['qualified']
    assert sum(x['qualified'] for x in report['daily'])==sum(x['qualified'] for x in report['metrics'])
    for r in report['latest'].values():
        for target in r['forecasts']:
            if target['status']=='qualified':assert target['actual_ms'] and target['actual'] is not None
    assert before==(dig(p),dig(ledger))
    # A report can't reveal outcomes scored after its wall-clock cutoff.
    earlier=view.read_report(ledger.parent,p,24,clock=lambda:NOW)
    assert earlier['counts']['qualified']==0 and earlier['counts']['pending']==8
    assert view.read_report(ledger.parent,p,24,clock=lambda:NOW+25*60*MIN)['status']=='pending'


def test_api_cache_validation_and_no_source_reads(case,monkeypatch):
    p,cfg,ledger,db=populated(case,monkeypatch)
    real=view.read_report
    calls=[]
    def read(root,source,hours):
        calls.append(hours)
        return real(root,source,hours,clock=lambda:NOW)
    monkeypatch.setattr(view,'read_report',read)
    monkeypatch.setattr(f,'read_source',lambda *a,**k:pytest.fail('source scan'))
    client=app.create_app(cfg,p).test_client()
    assert client.get('/api/forecast-analysis').json['counts']['pending']==8
    assert client.get('/api/forecast-analysis?hours=24').status_code==200
    assert client.get('/api/forecast-analysis?hours=168').status_code==200
    assert client.get('/api/forecast-analysis?hours=672').status_code==200
    assert calls==[24,168,672]
    for x in ('1','100000','abc','24.0',''):
        assert client.get('/api/forecast-analysis?hours='+x).status_code==400
    assert client.post('/api/forecast-analysis').status_code==405


def test_wrong_ledger_fails_closed(case,monkeypatch):
    p,cfg,ledger,db=case
    monkeypatch.setattr(f,'default_ledger',lambda root:p)
    client=app.create_app(cfg,p).test_client()
    before=dig(p)
    result=client.get('/api/forecast-analysis')
    assert result.status_code==503 and result.json['status']=='unavailable'
    assert before==dig(p)
