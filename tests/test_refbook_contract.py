"""Структурный контракт справочника культуры.

До пакета 0 справочник был единственным входом конвейера **без структурной
проверки вообще**: ни модели Pydantic, ни `CHECK_*`
(`TASK_crop_expansion.md`, находка 2). Следствие – находка 1: `CROPCALC`
читает `refbook["base_temp_c"]` прямым обращением, и справочник без этого
ключа даёт необработанный `KeyError` вместо понятного отказа. Политика
контрактов это прямо запрещает: «Структурная ошибка … не должна проявляться
как `KeyError`» (`docs/contracts/SCHEMA_POLICY.md`).

Решение Р6, пункт 2: справочник с неизвестным разделом или без обязательного
ключа отвергается **при загрузке**, с сообщением, называющим файл и место.
Обязательные ключи – `base_temp_c` и `maturity_groups`.

Решение владельца 24.09: раздела `cultivars` в справочнике **больше нет**.
Таблица сортов переехала в `cultivars/<слаг>.yaml`, потому что справочник
уходит модели в пакет второго прохода целиком, а таблица нужна только коду на
стороне A. Три проверки этого файла из пакета 0 перевёрнуты: `cultivars` был
обязательным ключом, теперь он неизвестный раздел и даёт отказ.

Справочник не версионируется полем `schema`: это файл, который владелец
заполняет руками, а не артефакт, порождённый кодом. Поэтому проверяется
состав и типы, но не version boundary.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

import CROPCALC
from artifact_contracts import ArtifactContractError, validate_refbook


REPO_ROOT = Path(__file__).resolve().parent.parent
REFBOOK_DIR = REPO_ROOT / "refbook"


def _corn() -> dict:
    return yaml.safe_load((REFBOOK_DIR / "corn.yaml").read_text(encoding="utf-8"))


# ------------------------------------------------- настоящие справочники живы

@pytest.mark.parametrize("filename", ["corn.yaml", "sunflower.yaml"])
def test_shipped_refbooks_satisfy_the_contract(filename):
    """Оба существующих справочника проходят контракт без правок.

    Контракт вводится под уже написанные файлы, а не наоборот: правка,
    отвергающая `corn.yaml` или `sunflower.yaml`, ломает работающий конвейер.
    """
    payload = yaml.safe_load((REFBOOK_DIR / filename).read_text(encoding="utf-8"))
    assert validate_refbook(payload, str(REFBOOK_DIR / filename)) == payload


def test_all_sections_of_the_shipped_refbooks_are_allowed():
    """Разделы существующих файлов – и есть закрытый список допустимых.

    Иначе контракт был бы либо уже сломан, либо шире, чем нужно.
    """
    for filename in ("corn.yaml", "sunflower.yaml"):
        payload = yaml.safe_load((REFBOOK_DIR / filename).read_text(encoding="utf-8"))
        validate_refbook(payload, filename)


# ----------------------------------------------------- обязательные ключи

@pytest.mark.parametrize("key", ["base_temp_c", "maturity_groups"])
def test_missing_required_key_is_rejected(key):
    payload = _corn()
    del payload[key]
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    message = str(exc.value)
    assert key in message
    assert "refbook/wheat.yaml" in message


def test_a_refbook_carrying_a_cultivars_section_is_rejected():
    """Перевёрнутая проверка пакета 0: `cultivars` в справочнике – отказ.

    Раньше ключ был обязательным, а пустая таблица – законным состоянием.
    Решением владельца 24.09 таблица сортов переехала в `cultivars/<слаг>.yaml`:
    справочник уходит модели в пакет целиком, и возить в нём словарь гибридов,
    который читает только код на стороне A, незачем.

    Отказ, а не молчаливое игнорирование: оставленный, но никем не читаемый
    ключ кто-нибудь заполнит снова и будет выяснять, почему ничего не
    происходит.
    """
    payload = _corn()
    payload["cultivars"] = {}
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/corn.yaml")
    assert "cultivars" in str(exc.value)


def test_base_temp_c_must_be_a_number():
    """Строка вместо числа отвергается, а не доезжает до арифметики.

    `gdd_accumulated()` вычитает `base_temp_c` из суточной средней: строка
    там дала бы `TypeError` внутри расчёта.
    """
    payload = _corn()
    payload["base_temp_c"] = "десять"
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "base_temp_c" in str(exc.value)


def test_base_temp_c_may_be_fractional():
    payload = _corn()
    payload["base_temp_c"] = 5.5
    assert validate_refbook(payload, "refbook/wheat.yaml")["base_temp_c"] == 5.5


# --------------------------------------------------- закрытый список разделов

def test_unknown_section_is_rejected_and_named():
    """Неизвестный раздел – отказ, и сообщение называет именно его.

    Опечатка в имени раздела иначе прошла бы молча: код читает три ключа,
    а всё остальное уезжает модели как есть, и подменённый раздел просто
    не попал бы ни к тому, ни к другому.
    """
    payload = _corn()
    payload["maturity_grops"] = {"раннеспелая": {}}
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "maturity_grops" in str(exc.value)


def test_known_optional_sections_are_accepted_when_absent():
    """Разделы, которые читает только модель, не обязательны.

    Справочник без `pests` или `quality_params` беднее, но структурно
    законен: код эти разделы не читает вовсе.
    """
    payload = _corn()
    for section in ("phases", "thresholds", "quality_params", "pests",
                     "needs_review", "harvest_targets", "yield_components",
                     "crop", "latin"):
        payload.pop(section, None)
    assert validate_refbook(payload, "refbook/wheat.yaml")


# --------------------------------------------- внутренности maturity_groups

def test_maturity_group_without_gdd_bounds_is_rejected():
    """`gdd_min`/`gdd_max` обязательны внутри группы спелости.

    `days_to_maturity_range()` читает `group["gdd_min"]` прямым обращением –
    ровно тот же `KeyError` одной строкой дальше, что и у `base_temp_c`.
    Закрывается тем же контрактом.
    """
    payload = _corn()
    payload["maturity_groups"] = {"среднеспелая": {"gdd_max": 2300, "src": "memory"}}
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "gdd_min" in str(exc.value)


def test_maturity_group_bounds_must_be_numbers():
    payload = _corn()
    payload["maturity_groups"] = {
        "среднеспелая": {"gdd_min": "1400", "gdd_max": 1600, "src": "memory"}}
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "gdd_min" in str(exc.value)


def test_maturity_groups_must_be_a_mapping():
    payload = _corn()
    payload["maturity_groups"] = ["раннеспелая", "среднеспелая"]
    with pytest.raises(ArtifactContractError):
        validate_refbook(payload, "refbook/wheat.yaml")


# --------------------------------------------------- точка входа CROPCALC

def test_load_refbook_rejects_a_broken_file_instead_of_failing_later(tmp_path, monkeypatch):
    """Отказ приходит из загрузки, а не из арифметики через сто строк.

    До контракта `load_refbook()` возвращал любой словарь, и справочник без
    `base_temp_c` падал позже, уже внутри `calc_vegetation`, с голым
    `KeyError: 'base_temp_c'` без имени файла.
    """
    broken = copy.deepcopy(_corn())
    del broken["base_temp_c"]
    bad_dir = tmp_path / "refbook"
    bad_dir.mkdir()
    (bad_dir / "corn.yaml").write_text(
        yaml.safe_dump(broken, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(CROPCALC, "HERE", tmp_path)

    with pytest.raises(ArtifactContractError) as exc:
        CROPCALC.load_refbook("кукуруза")
    message = str(exc.value)
    assert "base_temp_c" in message
    assert "corn.yaml" in message


def test_load_refbook_still_returns_none_for_a_crop_without_a_file():
    """«Справочника нет» – по-прежнему `None`, а не отказ.

    Культура вне `REFBOOK_FILES` и отсутствующий файл остаются штатным
    состоянием: вегетация становится протоколом. Контракт проверяет
    содержимое существующего файла, а не наличие файла.
    """
    assert CROPCALC.load_refbook("колосовые") is None
    assert CROPCALC.load_refbook(None) is None


def test_load_refbook_reads_the_shipped_files():
    for family in ("кукуруза", "подсолнечник"):
        loaded = CROPCALC.load_refbook(family)
        assert loaded["base_temp_c"] is not None
        assert "maturity_groups" in loaded
        assert "cultivars" not in loaded


# ================================================ региональные уточнения

def _with_regional(regional, section="pests"):
    payload = _corn()
    payload[section][0]["regional"] = regional
    return payload


def test_the_shipped_refbooks_carry_the_regional_policy_sentence():
    """Фраза о базовом значении – обязательное поле уровня файла.

    Решение владельца 25.09, пункт 7: когда уточнения для региона кейса нет,
    действует базовое значение, и это сказано модели в самом справочнике.
    Формулировка фиксированная, поэтому контракт сверяет её дословно, а не
    просто требует непустую строку: иначе каждый новый справочник сказал бы
    это своими словами.
    """
    from artifact_contracts import REFBOOK_REGIONAL_POLICY

    for filename in ("corn.yaml", "sunflower.yaml"):
        payload = yaml.safe_load((REFBOOK_DIR / filename).read_text(encoding="utf-8"))
        assert " ".join(payload["regional_policy"].split()) == \
               " ".join(REFBOOK_REGIONAL_POLICY.split())


def test_the_policy_field_is_required():
    payload = _corn()
    del payload["regional_policy"]
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "regional_policy" in str(exc.value)


def test_a_reworded_policy_is_rejected():
    payload = _corn()
    payload["regional_policy"] = "уточнений может не быть, тогда берите общее"
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(payload, "refbook/wheat.yaml")
    assert "regional_policy" in str(exc.value)


def test_a_policy_differing_only_by_line_breaks_is_accepted():
    """Свёрнутый скаляр YAML переносит строки иначе – это не рассогласование."""
    payload = _corn()
    payload["regional_policy"] = payload["regional_policy"].replace(" ", "\n  ")
    assert validate_refbook(payload, "refbook/corn.yaml")


@pytest.mark.parametrize("section", ["pests", "thresholds"])
def test_a_valid_regional_refinement_passes(section):
    payload = _with_regional(
        [{"regions": [5, 6], "note": "порог ниже", "src": "источник"}], section)
    assert validate_refbook(payload, "refbook/corn.yaml")


@pytest.mark.parametrize("section", ["pests", "thresholds"])
def test_an_empty_regional_list_is_rejected(section):
    """Пустой список запрещён – решение владельца.

    Иначе появилось бы третье состояние между «уточнений нет» и «уточнения
    есть», и по файлу нельзя было бы понять, искали их или нет.
    """
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(_with_regional([], section), "refbook/corn.yaml")
    assert "regional" in str(exc.value)


@pytest.mark.parametrize("missing", ["regions", "note", "src"])
def test_every_field_of_a_refinement_is_required(missing):
    """`src` обязателен наравне с остальным.

    Уточнение без источника хуже отсутствующего: оно выглядит проверенным.
    """
    refinement = {"regions": [5], "note": "порог ниже", "src": "источник"}
    del refinement[missing]
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(_with_regional([refinement]), "refbook/corn.yaml")
    assert missing in str(exc.value)


def test_an_unknown_field_in_a_refinement_is_rejected():
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(_with_regional(
            [{"regions": [5], "note": "n", "src": "s", "порог": 3}]),
            "refbook/corn.yaml")
    assert "порог" in str(exc.value)


@pytest.mark.parametrize("regions", [[13], [0], [5, 13], ["5"], []])
def test_refinement_regions_stay_within_the_listing_numbering(regions):
    """Нумерация та же, что в таблице сортов: 1–12.

    Тринадцатый регион существует только в таблице субъектов; в справочнике и
    в сортах его нет, и схлопывание делается до сопоставления, а не здесь
    (`regions.collapse_to_listing_region`, `TAILS.md` 25.09).
    """
    with pytest.raises(ArtifactContractError):
        validate_refbook(_with_regional(
            [{"regions": regions, "note": "n", "src": "s"}]), "refbook/corn.yaml")


def test_regions_of_a_refinement_must_not_repeat():
    """Повтор внутри одного уточнения называется своей причиной.

    Внешняя проверка «один регион – одно уточнение» тоже его перехватила бы,
    но сообщила бы «уточнениями [0] и [0]», что читателя только запутает.
    Поэтому проверка внутри уточнения отдельная, и тест сверяет именно её
    сообщение – иначе он не отличал бы одну проверку от другой.
    """
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(_with_regional(
            [{"regions": [5, 5], "note": "n", "src": "s"}]), "refbook/corn.yaml")
    assert "указан в уточнении дважды" in str(exc.value)


def test_two_refinements_must_not_claim_the_same_region():
    """Один регион – одно уточнение, иначе какое из них действует.

    Выбирать первое подходящее нельзя по той же причине, по которой нельзя
    выбирать первое совпадение имени сорта.
    """
    with pytest.raises(ArtifactContractError) as exc:
        validate_refbook(_with_regional([
            {"regions": [5, 6], "note": "одно", "src": "s"},
            {"regions": [6, 7], "note": "другое", "src": "s"},
        ]), "refbook/corn.yaml")
    assert "6" in str(exc.value)


def test_a_record_without_refinements_is_still_valid():
    """Уточнений нет – справочник законен, это обычное состояние."""
    payload = _corn()
    assert all("regional" not in pest for pest in payload["pests"])
    assert validate_refbook(payload, "refbook/corn.yaml")
