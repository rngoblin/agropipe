import pytest
from evals.preparation_corpus import CROPS,SCENARIOS,inputs,spec
from agronomy.standard import assess,validate,AssessmentStop

@pytest.mark.parametrize('crop',CROPS)
@pytest.mark.parametrize('scenario',SCENARIOS)
def test_corpus_contracts(crop,scenario):
    e,r=inputs(crop,scenario);expected=spec(crop,scenario)
    if scenario=='reference_mismatch':
        with pytest.raises(AssessmentStop,match='unknown observation'):assess(e,r,case_id='synthetic')
    else:
        a=assess(e,r,case_id='synthetic')
        if scenario in {'insufficient','contradictory'}:
            with pytest.raises(AssessmentStop):validate(a,e,r,case_id='synthetic',automatic=True)
        else:validate(a,e,r,case_id='synthetic',automatic=True)
        assert all(not n['application_justified_now'] for n in a['nutrition'])

def test_inventory_has_no_invented_verified_sources():
    from evals.preparation_inventory import inventory
    result=inventory();assert not result['sources_registry']['sources']
    assert all(r['verification_status']!='VERIFIED' for r in result['rows'])
    assert {r['crop'] for r in result['rows']}==set(CROPS)
