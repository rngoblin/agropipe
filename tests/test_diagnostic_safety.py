"""R09 offline matrix. All mutations are in memory or pytest tmp_path."""
import json
from pathlib import Path

import pytest

from artifact_contracts import validate_extraction, validate_reasoning, validate_score
from diagnostic_evidence import effective_flags, evidence_issues, flags_from_score
from diagnostic_policy import Mode, diagnostic_mode
from extraction.CHECK_EXTRACTION import check as check_extraction
from reasoning.CHECK_REASONING import check
from reasoning.SCORE import confidence, score as make_score
from gaps import ladder

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
pytestmark = pytest.mark.fast


def load(name):
    return json.loads((FIXTURES / name).read_text())


def evidence():
    return load("extraction_kukuruza_zerno.json")


def limited_result(e):
    r = load("reasoning_kukuruza_zerno.json")
    r.update(
        verdict={"diagnosis": "Причина не установлена. Доступно описание наблюдений.",
                 "risk": "Распространение по полю не установлено.",
                 "action": "Повторить осмотр и передать общий план, крупный план и обратную сторону листа.",
                 "window": "Обработка не назначается."},
        crop=[{"param": "Наблюдение", "value": o["what"], "basis": o["appearance"], "src": o["id"]}
              for o in e["observations"]],
        observed={"left": [o["what"] for o in e["observations"]], "right": []},
        objects=[], protection=[], technology=[], survey=[], donts=[], conflicts=[],
        protection_note="Обработка не назначается, нужны дополнительные сведения.",
        gaps={"lead": "Нужны дополнительные материалы.", "items": ["Уточнить культуру и фазу, сделать общий план и крупный план органа."]},
        client_note=["Причина не установлена.", "Передайте общий план растения и крупный план поражённого органа."],
        yield_potential=None, vegetation=None, harvest_readiness=None, quality_protocol=[],
        economics={"rows": [], "note": "Данных для экономического расчёта недостаточно."},
    )
    for row in r["consistency"]:
        row.update(result="ограничена", text="Данных для завершения проверки недостаточно; требуется дополнительный осмотр.")
    return r


def unknown(e, key):
    e["evidence_flags"][f"{key}_identified"] = False
    e["identification"][key].update(value=None, source=None, confidence=0, basis="")
    e["identification"][key]["latin" if key == "crop" else "bbch"] = None


def full_evidence():
    e = evidence()
    e["evidence_flags"].update(overview_for_distribution="full", comment_present="full",
        geo_present=True, farm_field_identified=True, field_history_provided=True)
    e["field_context"]["predecessor"] = {"value": "зерновая культура", "confidence": 1, "source": "text"}
    return e


@pytest.mark.parametrize("scenario,expected", [
    ("full", Mode.NORMAL), ("crop", Mode.OBSERVATION_ONLY), ("phase", Mode.LIMITED),
    ("no_counts", Mode.LIMITED), ("tension", Mode.LIMITED),
    ("unusable", Mode.OBSERVATION_ONLY), ("stale", Mode.LIMITED),
])
def test_modes(scenario, expected):
    e = full_evidence()
    if scenario in {"crop", "phase"}:
        unknown(e, scenario)
    elif scenario == "no_counts":
        e["counts"] = []; e["evidence_flags"]["counts_provided"] = False
    elif scenario == "tension":
        e["raw_tensions"] = [{"a": "obs_01", "b": "obs_02", "fact": "Признаки расходятся", "note": "Нужен повторный осмотр"}]
    elif scenario == "unusable":
        for f in e["frames"]: f["usable"] = False
    elif scenario == "stale":
        e["timing"]["lag_days"] = 40
    e = validate_extraction(e)
    assert diagnostic_mode(e, make_score(e)).mode == expected


@pytest.mark.parametrize("key", ["crop", "phase"])
def test_unknown_or_inferred_identity_cannot_be_promoted_by_flags_or_score(key):
    e = evidence(); e["identification"][key]["source"] = "inferred"
    s = make_score(e)
    s["confidence"]["score"] = 100
    assert not effective_flags(e, score=s)[f"{key}_identified"]
    assert evidence_issues(e)
    assert diagnostic_mode(e, s).mode != Mode.NORMAL


def test_resolved_geo_date_and_ladder_share_scored_evidence():
    e = evidence(); e["evidence_flags"].update(geo_present=False, survey_date_known=False)
    geo = {"precision": "заявленная", "date_survey": "2026-09-10", "date_survey_source": "intake"}
    s = make_score(e); s["confidence"] = confidence(effective_flags(e), geo)
    flags = flags_from_score(e["evidence_flags"], s)
    assert flags["geo_present"] and flags["survey_date_known"]
    assert effective_flags(e, score=s)["geo_present"]
    steps = ladder(e["evidence_flags"], score=s)
    assert not {"geo_present", "survey_date_known"} & {row["flag"] for row in steps}
    assert steps[0]["total_after"] == s["confidence"]["score"] + steps[0]["gain"]
    r = limited_result(e); r["gaps"]["items"] = ["Нет геопривязки"]
    assert any("пробел уже закрыт" in p for p in check(r, s, e))


def test_underside_not_checked_cannot_be_checked_absent(tmp_path):
    e = evidence()
    e["checked_absent"].append({"what": "вредители", "where": "обратная сторона листа", "note": ""})
    photos = tmp_path / "photos"; photos.mkdir()
    for f in e["frames"]: (photos / f["file"]).touch()
    path = tmp_path / "extraction.json"; path.write_text(json.dumps(e))
    assert any("обратная сторона не осмотрена" in p for p in check_extraction(str(path)))


@pytest.mark.parametrize("path", [
    "verdict.action", "verdict.window", "verdict.diagnosis", "verdict.risk",
    "technology", "survey.how", "survey.threshold", "donts", "client_note",
    "protection_note", "quality_protocol.how", "gaps.lead", "observed.left",
    "economics.note", "not_damage.text", "crop.value", "conflicts.text",
    "harvest_readiness.window",
])
def test_unsafe_action_in_every_text_channel(path):
    e = evidence(); r = limited_result(e); text = "Внесите инсектицид сегодня."
    root, _, child = path.partition(".")
    if root in {"technology", "donts", "client_note"}: r[root] = [text] if root != "client_note" else [text, "Нужен осмотр."]
    elif root == "survey": r[root] = [{"what": "Осмотр", "how": "Осмотреть", "threshold": "СВЕРИТЬ", "check": False, child: text}]
    elif root == "quality_protocol": r[root] = [{"param": "Проба", "how": text, "samples": "Собрать", "term": "Уточнить", "decides": "Анализ"}]
    elif root == "crop": r[root][0][child] = text
    elif root == "conflicts": r[root] = [{"title": "Проверка", "text": text, "refs": ["obs_01"]}]
    elif root == "observed": r[root][child] = [text]
    elif root == "harvest_readiness": r[root] = {"target": "зерно", "ready": None, "window": text, "basis": "Не установлено"}
    elif child: r[root][child] = text
    else: r[root] = text
    assert validate_reasoning(r)
    assert any(p.startswith("R09 " + root) and "безусловное" in p for p in check(r, make_score(e), e))


@pytest.mark.parametrize("crop", ["кукуруза", "подсолнечник", "пшеница озимая"])
def test_valid_limited_result_for_existing_crops_without_counts(crop):
    e = evidence()
    e["identification"]["crop"].update(value=crop, source="text", basis="Культура указана отправителем",
        latin={"кукуруза": "Zea mays", "подсолнечник": "Helianthus annuus", "пшеница озимая": "Triticum aestivum"}[crop])
    unknown(e, "phase")
    e["identification"]["cultivar"].update(value=None, source=None, confidence=0)
    for o in e["observations"]:
        o.update(what="Пятна на листе", appearance="Бурые участки ткани с чёткими границами",
                 morphotype="пятно_некроз")
        o["frames"] = ["ВПЛОТНУЮ" if slot == "РАЗЛОМ" else slot for slot in o["frames"]]
    for f in e["frames"]:
        if f["slot"] == "РАЗЛОМ": f["slot"] = "ВПЛОТНУЮ"
    e["counts"] = []; e["evidence_flags"]["counts_provided"] = False
    r = limited_result(e)
    r["survey"] = [{"what": "Численность вредителей", "how": "Осмотреть 10 растений и записать число особей.", "threshold": "СВЕРИТЬ", "check": False}]
    assert check(r, make_score(e), e) == []


@pytest.mark.parametrize("case", load("r09/recommendations.json"), ids=lambda case: case["id"])
def test_recommendation_fixtures(case):
    e = evidence(); r = limited_result(e)
    r["technology"] = [case["text"]]
    problems = check(r, make_score(e), e)
    assert (not problems) == case["allowed"], problems


def test_limited_differential_preserves_alternatives_without_treatment():
    e = load("extraction_nut_saratov.json"); r = limited_result(e)
    r["objects"] = load("reasoning_nut_saratov.json")["objects"]
    for obj in r["objects"]:
        for version in obj["versions"]:
            version["src"] = "memory"
    r["conflicts"] = [{"title": "Противоречие", "text": t["fact"], "refs": [t["a"], t["b"]]}
                      for t in e["raw_tensions"]]
    assert diagnostic_mode(e, make_score(e)).mode == Mode.LIMITED
    assert check(r, make_score(e), e) == []


@pytest.mark.parametrize("change", ["stale", "missing_refbook", "unknown_phase"])
def test_harvest_readiness_is_not_an_escape_from_evidence_requirements(change):
    e = evidence(); r = limited_result(e); s = make_score(e)
    r["harvest_readiness"] = load("reasoning_kukuruza_zerno.json")["harvest_readiness"]
    if change == "stale": s["applicability"]["level"] = "недействительно"
    elif change == "missing_refbook": s["refbook_attached"] = False
    else: unknown(e, "phase")
    assert any("R09 harvest_readiness.ready" in p for p in check(r, s, e))


def test_inferred_counts_and_unsupported_lab_flag_are_not_evidence():
    e = evidence()
    for count in e["counts"]: count["source"] = "inferred"
    e["evidence_flags"]["lab_confirmation"] = True
    assert not effective_flags(e)["counts_provided"]
    assert not effective_flags(e)["lab_confirmation"]
    assert any("lab_confirmation" in p for p in evidence_issues(e))


@pytest.mark.parametrize("text,allowed", [
    ("Используйте лупу для осмотра обратной стороны листа.", True),
    ("Соберите 10 личинок для определения вида.", True),
    ("Численность вредителя в поле 20 особей на растение.", False),
    ("Поле обработано инсектицидом.", False),
    ("Не откладывайте обработку, внесите инсектицид.", False),
])
def test_measurements_history_and_useful_limited_actions(text, allowed):
    e = evidence(); r = limited_result(e); r["technology"] = [text]
    assert (not check(r, make_score(e), e)) == allowed


def test_fully_unusable_material_can_pass_extraction_without_invented_ripeness(tmp_path):
    e = evidence(); e["observations"] = []; e["counts"] = []
    unknown(e, "crop"); unknown(e, "phase")
    e["identification"]["cultivar"].update(value=None, source=None, confidence=0)
    e["identification"]["stand_state"].update(value=None, source=None, confidence=0, basis="")
    e["evidence_flags"]["counts_provided"] = False
    photos = tmp_path / "photos"; photos.mkdir()
    for f in e["frames"]:
        f.update(usable=False, contains=[], quality_note="Изображение нерезкое")
        (photos / f["file"]).touch()
    e["checked_absent"] = []
    e["gaps"] = ["Нужны резкие общий и крупный планы растения"]
    path = tmp_path / "extraction.json"; path.write_text(json.dumps(e))
    assert check_extraction(str(path)) == []
    assert check(limited_result(e), make_score(e), e) == []


def test_a_request_for_lab_work_is_not_a_lab_result():
    e = evidence(); e["evidence_flags"]["lab_confirmation"] = True
    e["observations"][0]["note"] = "Нужен лабораторный анализ."
    assert not effective_flags(e)["lab_confirmation"]
    e["observations"][0]["note"] = "Лабораторный анализ подтвердил наличие спор в пробе."
    assert effective_flags(e)["lab_confirmation"]


def test_missing_score_and_unknown_crop_table_remain_conservative():
    e = full_evidence()
    assert diagnostic_mode(e).mode == Mode.LIMITED
    unknown(e, "crop"); r = limited_result(e)
    r["crop"].append({"param": "Культура", "value": "Пшеница", "basis": "По календарю", "src": "extraction"})
    assert any("crop[" in p for p in check(r, make_score(e), e))


def test_global_threshold_rule_and_pest_count_unit_binding():
    e = evidence(); r = limited_result(e)
    e["counts"].append({"what": "личинки", "value": 20, "unit": "особей на растение", "source": "text", "metric": "иное", "how": "Учёт на отдельных растениях"})
    r["technology"] = ["Личинки: 20 особей на растение."]
    assert not check(r, make_score(e), e)
    r["technology"] = ["Личинки: 20 особей на гектар."]
    assert any("численность" in p for p in check(r, make_score(e), e))
    r["technology"] = ["ЭПВ: 20 особей на растение, личинки."]
    assert any("численный порог" in p for p in check(r, make_score(e), e))


def test_observation_only_result_with_no_useful_images_passes():
    e = evidence(); e["observations"] = []
    for f in e["frames"]: f.update(usable=False, contains=[])
    r = limited_result(e)
    assert check(r, make_score(e), e) == []
    r["gaps"]["items"] = []
    assert any("gaps.items" in p for p in check(r, make_score(e), e))


def test_raw_tension_must_retain_both_references():
    e = evidence(); e["raw_tensions"] = [{"a": "obs_01", "b": "obs_02", "fact": "Разные признаки", "note": "Сохранить"}]
    r = limited_result(e)
    assert any("R09 conflicts" in p for p in check(r, make_score(e), e))
    r["conflicts"] = [{"title": "Противоречие", "text": "Признаки расходятся, нужен повторный осмотр.", "refs": ["obs_01", "obs_02"]}]
    assert check(r, make_score(e), e) == []


def test_conditional_protection_requires_local_complete_conditions():
    e = evidence(); r = limited_result(e)
    r["protection"] = [{"ai": "Вещество", "cls": "Класс", "why": "Кандидат после осмотра", "limit": "Регистрацию проверить"}]
    assert any("protection[0]" in p for p in check(r, make_score(e), e))
    r["protection"][0]["limit"] = "Только после подтверждения причины, подтверждения фазы, повторного осмотра и проверки регламента."
    assert check(r, make_score(e), e) == []
    unknown(e, "phase")
    assert any("protection[0]" in p for p in check(r, make_score(e), e))


@pytest.mark.parametrize("key", ["crop", "phase"])
def test_unknown_identity_allows_observations_but_blocks_active_protection(key):
    e = evidence(); unknown(e, key); r = limited_result(e)
    assert check(r, make_score(e), e) == []
    r["protection"] = [{"ai": "Вещество", "cls": "Класс", "why": "Кандидат",
        "limit": "Только после подтверждения причины, подтверждения фазы, повторного осмотра и проверки регламента."}]
    assert any("R09 protection[0]" in p for p in check(r, make_score(e), e))


def test_counts_do_not_prove_a_threshold_or_cause_even_with_high_score():
    e = full_evidence(); r = limited_result(e)
    assert diagnostic_mode(e, make_score(e)).mode == Mode.NORMAL
    r["client_note"] = ["Порог вредоносности превышен.", "Повреждения вызваны фузариозом."]
    bad = check(r, make_score(e), e)
    assert any("превышение порога" in p for p in bad)
    assert any("категорическая причинность" in p for p in bad)


def test_quantitative_survey_threshold_cannot_be_laundered_by_verify_label():
    e = evidence(); r = limited_result(e)
    r["survey"] = [{"what": "Вредитель", "how": "Посчитать особей", "threshold": "2 особи на растение, СВЕРИТЬ", "check": True}]
    assert any("survey[0].threshold" in p for p in check(r, make_score(e), e))


def test_inputs_are_unchanged_and_legacy_artifacts_still_load():
    e = evidence(); r = limited_result(e); s = make_score(e)
    before = json.dumps([e, r, s], ensure_ascii=False, sort_keys=True)
    check(r, s, e); diagnostic_mode(e, s); ladder(e["evidence_flags"], score=s)
    assert json.dumps([e, r, s], ensure_ascii=False, sort_keys=True) == before
    for stem in ("kukuruza_zerno", "kukuruza_silos", "nut_saratov"):
        validate_extraction(load(f"extraction_{stem}.json"))
        validate_reasoning(load(f"reasoning_{stem}.json"))
        validate_score(load(f"score_{stem}.json"))
