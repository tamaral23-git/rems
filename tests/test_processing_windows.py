from datetime import date, datetime, timezone
import pytest
from rems.processing_windows import Observation as O, Window, prepare, calendar_day

def run(rows, **kw):
    return prepare('temperature_c','C',rows,Window(0,100),max_gap_ms=50,**kw)

def test_boundary_neighbors():
    p=run([O(110,110,3),O(60,60,2),O(20,20,1),O(-10,-10,0)])
    assert p.covered_ms==100 and p.coverage==1
    assert [r.observed_ms for r in p.points]==[20,60]

def test_duplicate():
    p=run([O(20,30,1),O(20,25,1),O(40,40,2)])
    assert p.points[0].received_ms==25 and dict(p.quality_counts)['duplicate']==1

def test_conflict_barrier():
    p=run([O(0,0,1),O(20,20,2),O(20,21,3),O(40,40,4)])
    assert p.covered_ms==0 and dict(p.quality_counts)['conflict']==2

def test_invalid_barrier():
    p=run([O(0,0,1),O(20,20,2,'bad'),O(40,40,4)])
    assert p.covered_ms==0 and dict(p.quality_counts)['invalid']==1

def test_gap():
    p=run([O(0,0,1),O(80,80,2),O(100,100,3)])
    assert p.covered_ms==20 and dict(p.quality_counts)['excessive_gap']==1

def test_empty():
    assert run([]).coverage==0

def test_validity():
    p=run([O(0,0,1),O(20,20,2),O(40,40,3)],valid_from_ms=20,valid_to_ms=40)
    assert len(p.points)==1 and p.covered_ms==0

def test_local_day():
    w=calendar_day(date(2026,11,29))
    assert datetime.fromtimestamp(w.start_ms/1000,timezone.utc).isoformat()=='2026-11-28T14:00:00+00:00'
    assert w.end_ms-w.start_ms==86400000

def test_invalid_window():
    with pytest.raises(ValueError): Window(10,10)

def test_invalid_gap():
    with pytest.raises(ValueError): prepare('temperature_c','C',[],Window(0,100),max_gap_ms=0)
