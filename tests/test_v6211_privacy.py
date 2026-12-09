import pytest
from llm_execution.contracts import StageName
from server_boundary.privacy import assert_result_privacy,ResultPrivacyError
pytestmark=pytest.mark.fast

@pytest.mark.parametrize('text',['Не указан район выращивания.','Район выращивания не указан.'])
def test_exact_nonidentifying_gap(text):
    assert_result_privacy(StageName.REASONING,{'gaps':{'items':[text]}})

@pytest.mark.parametrize('text',['Кировский район','ленинский район','Не указан район выращивания. Кировский район',
                                'ул. Ленина, дом 5','test@example.com'])
def test_identifying_gap_still_blocked(text):
    with pytest.raises(ResultPrivacyError):assert_result_privacy(StageName.REASONING,{'gaps':{'items':[text]}})


def test_other_fields_not_exempt():
    with pytest.raises(ResultPrivacyError):assert_result_privacy(StageName.REASONING,{'recommendation':'Не указан район выращивания.'})
