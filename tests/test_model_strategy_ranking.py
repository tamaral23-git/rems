from copy import deepcopy
import pytest
from rems import model_strategy_ranking as q, model_strategy as strategy
from rems.model_conditions import distances
from test_model_strategy import fixture, BASE


def room(t=(27.7,27.8),ah=(16.2,16.3),initial=(.5,2.)):
    return {'state':'conditional_estimate','prediction':[(t[0]+t[1])/2,(ah[0]+ah[1])/2],
            'marginal_intervals':[list(t),list(ah)],'initial_distance':list(initial)}


def candidate(name,energy=.1,lv=None,br=None,scenario='recent',qualified=True):
    return {'id':name,'scenario_id':scenario,'conditional_kwh':energy,
            'conditional_cost_usd':energy*.5,'both_room_estimates':qualified,
            'rooms':{'living_room':lv or room(),'bedroom':br or room()}}


def compare(rows,reference=None):
    return q.rank({'reference':reference,'candidates':rows,'scenarios':[{'id':x} for x in sorted({c['scenario_id'] for c in rows})]},BASE)


def test_departure_envelope_contains_pointwise_distances_and_corner_extrema():
    r=room((26.,29.),(15.,19.))
    bounds=q.envelope(r,BASE)
    actual=[distances({'values':[26+i*.03,15+j*.04]},BASE) for i in range(101) for j in range(101)]
    for i in range(2):
        assert bounds[i]==pytest.approx([min(x[i] for x in actual),max(x[i] for x in actual)],abs=.004)
    assert q.envelope(room((28.5,29.),(18.,19.)),BASE)[0]==pytest.approx([.5,1.])


def test_identical_inband_envelopes_rank_by_energy_without_weights():
    a=candidate('a',.1);b=candidate('b',.2);c=candidate('c',.3)
    # use an entirely in-band T/AH rectangle under the actual objective
    for x in (a,b,c):
        x['rooms']={k:room((27.75,27.75),(16.2,16.2)) for k in q.ROOMS}
    g=compare([c,b,a],b)['groups']['recent']
    assert g['fronts']==[['a'],['b'],['c']]
    item={x['candidate_id']:x for x in g['items']}
    assert item['a']['reference_relation']=='dominates_reference'
    assert item['b']['reference_relation']=='unresolved'
    assert item['c']['reference_relation']=='dominated_by_reference'
    assert item['a']['conditional_cost_delta_usd']==pytest.approx(-.05)


def test_tradeoffs_and_overlapping_uncertainty_are_not_resolved_by_cost():
    a=candidate('cheap',.08,lv=room((28.3,29.),(17.,20.)))
    b=candidate('better-LV',.12,lv=room((27.7,28.3),(16.5,18.)))
    c=candidate('better-BR',.12,br=room((27.5,28.),(16.,17.)))
    g=compare([a,b,c])['groups']['recent']
    assert g['fronts']==[['better-BR','better-LV','cheap']]
    assert g['reference_assessment'] is None
    assert all(x['reference_relation']=='not_comparable' for x in g['items'])


def test_missing_room_evidence_invalid_envelope_and_reference_do_not_rank():
    a=candidate('a',qualified=False)
    b=candidate('b');b['rooms']['bedroom']['state']='withheld'
    c=candidate('c',lv=room((-41.,28.),(15.,16.)))
    d=candidate('d',energy=float('nan'))
    e=candidate('e')
    e['rooms']['bedroom']['marginal_intervals'][1]=[18.,17.]
    z=compare([a,b,c,d,e],a)
    assert z['state']=='withheld' and z['recent_eligible_count']==0
    assert all(x['tier'] is None for x in z['groups']['recent']['items'])
    assert z['recommendation'] is None
    assert z['groups']['recent']['reference_assessment'] is None


def test_scenarios_never_compete_and_partial_eligibility_exposed():
    a=candidate('a',.2);b=candidate('b',.05,scenario='historical-low')
    c=candidate('c',.01,qualified=False)
    z=compare([a,b,c],a)
    assert z['state']=='limited' and z['recent_front_count']==1
    assert z['groups']['recent']['fronts']==[['a']]
    assert z['groups']['recent']['excluded_count']==1
    sensitivity=z['groups']['historical-low']
    assert sensitivity['fronts']==[['b']]
    assert sensitivity['items'][0]['conditional_energy_delta_kwh'] is None
    assert sensitivity['items'][0]['reference_relation']=='not_comparable'


def test_progress_is_endpoint_not_recovery_and_missing_tariff_keeps_energy():
    a=candidate('a',lv=room((28.1,28.2),(17.4,17.6),initial=(1.,0.)))
    a['conditional_cost_usd']=None
    result,why=q.assessment(a,BASE)
    assert why is None
    assert result['rooms']['living_room']['temperature_progress']=='closer_envelope'
    assert q.endpoint_progress(.1,[.2,.3])=='farther_envelope'
    assert q.endpoint_progress(.1,[0,.2])=='uncertain'
    assert q.endpoint_progress(.1,[0,0])=='in_band_envelope'
    assert compare([a],a)['groups']['recent']['items'][0]['conditional_cost_delta_usd'] is None


def test_integration_no_skill_withheld_and_qualified_fixture_compared():
    for effect in (True,False):
        report,evidence,live,issue=fixture(effect)
        z=strategy.compare(report,evidence,live,issue,schedule_supported=True)
        ranking=z['ranking']
        assert z['recommendation'] is None and ranking['recommendation'] is None
        assert ranking['recent_eligible_count']<=z['counts']['conditional_estimates_both']
        if effect:
            assert ranking['recent_eligible_count']>0
            assert sum(len(x) for x in ranking['groups']['recent']['fronts'])==ranking['recent_eligible_count']
        else:
            assert ranking['state']=='withheld' and not ranking['groups']['recent']['fronts']
            assert z['counts']['local_support_both']>0


def test_no_context_and_v2_never_reused():
    from rems import strategy_service as svc
    assert q.rank({},BASE)['state']=='pending'
    active={'id':'model','spec_id':'spec'}
    old={'version':'operating-strategy-v2','state':'evaluated','issued_ms':1,'model_revision_id':'model','spec_id':'spec'}
    assert not svc.reusable(old,active,2)
