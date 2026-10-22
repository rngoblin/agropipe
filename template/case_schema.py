#!/usr/bin/env python3
"""Формальная схема case.json (TASK_polish_queue.md, блок C4).

Контракт – experiments/visual-v2/RECON.md §4 (верхнеуровневые ключи, которые
читает zakluchenie.html.j2), уточнён по факту реальных данных: build_case.py
конструирует harvest_readiness/yield_potential/vegetation всегда как ключ
(значение – возможно пустой словарь {} на кейсах старше этих полей), не
пропускает ключ вовсе – модели ниже принимают такой пустой словарь как
валидный (все поля этих трёх веток опциональны).

pydantic здесь и до этой задачи (обязательная зависимость fastapi, см.
requirements.txt) – раньше не использовался ни для чего, кроме fastapi самого
(AUDIT4, дефект 14). Прежнее решение (TASK_v3_1, блок C: заменить валидацию
схемой сверкой ключей со скриптом, CHECK_fixtures.py) отменено осознанно в
этой задаче – сверка ключей не ловила типы и форму вложенных полей, только
множество ключей верхнего уровня.

    from template.case_schema import Case
    Case.model_validate(case_dict)   # ValidationError, если форма не та
"""
from __future__ import annotations

from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from survey_timing import SurveyTimingV1


CASE_VERSION = "0.1"
OUTCOME_SCHEMA = "agro.outcome/v1.0"


class Strict(BaseModel):
    """Неизвестное поле – ошибка, а не молчаливо проигнорированное значение:
    расхождение должно проявляться здесь, а не кривым PDF у клиента."""
    model_config = ConfigDict(extra="forbid")


class Meta(Strict):
    case_id: str
    title: str
    event_type: Optional[str] = None
    version: Literal["0.1"]
    status: str
    date_survey: Optional[str] = None
    date_survey_source: Optional[str] = None
    date_mismatch_note: Optional[str] = None
    date_intake: Optional[str] = None
    lag_days: Optional[int] = None
    urgency: Optional[str] = None
    executor: str
    presenter: str = ""
    prompt_version: Optional[str] = None
    refbook_version: Optional[str] = None
    # Подключён ли справочник культуры. Три состояния: True, False,
    # None – неизвестно (кейс собран до пакета 0, пункт 3). Разрешено
    # владельцем 22.09 как одно необязательное поле под ноту в документе.
    refbook_attached: Optional[bool] = None
    generated_at: str


class Applicability(SurveyTimingV1):
    level: str
    lag_days: Optional[int] = None
    mobile: Optional[bool] = None
    note: str = ""
    # Timing-поля наследуются из SurveyTimingV1: reasoning/SCORE.py переносит
    # один валидированный EXIF-first контракт из geo.resolve_date().


class Verdict(Strict):
    diagnosis: str
    confidence: int
    confidence_band: str
    risk: str
    action: str
    window: str
    applicability: Applicability


class FarmRow(Strict):
    param: str
    value: str


class Farm(Strict):
    provided: bool
    missing: str = ""
    note: str = ""
    rows: list[FarmRow] = []


class OwnerTreatmentHistory(Strict):
    """Verified owner history, separate from observations inferred from photos."""

    provenance: str
    intake_sha256: str
    projection_sha256: str
    items: list[FarmRow]


class CropRow(Strict):
    param: str
    value: Optional[str] = None
    basis: str = ""
    src: Optional[str] = None


class Observed(Strict):
    left: list[str] = []
    right: list[str] = []


class HarvestReadiness(Strict):
    """Пуст ({}) на кейсах старше этого поля – все поля опциональны."""
    target: Optional[str] = None
    ready: Optional[bool] = None
    window: Optional[str] = None
    basis: Optional[str] = None


class YieldPotential(Strict):
    status: Optional[str] = None
    range: Optional[str] = None
    note: Optional[str] = None


class Vegetation(Strict):
    status: Optional[str] = None
    gdd: Optional[float] = None
    maturity_group: Optional[str] = None
    days_to_maturity_range: Optional[list[int]] = None
    temperature_limit_date: Optional[str] = None
    harvest_window: Optional[str] = None
    limited: Optional[bool] = None
    assumptions: list[str] = []
    note: Optional[str] = None


class QualityProtocolRow(Strict):
    param: str
    how: str
    samples: str
    term: str
    decides: str


class Version(Strict):
    name: str
    sub: str = ""
    src: Optional[str] = None
    p: int
    text: str = ""
    # Сквозные поля из reasoning.json (build_case.py копирует версию целиком
    # через dict(v), затем добавляет text = merge_text(pro, contra) поверх –
    # не заменяет исходные поля. Шаблон читает только text, но сами поля в
    # case.json остаются, RECON.md §4 их не перечисляет как часть контракта
    # именно потому что шаблон их не трогает, а не потому что их нет в файле.
    pro: str = ""
    contra: str = ""
    distinguish: str = ""
    hold_reason: str = ""
    # R10-KNOWLEDGE-P1: ссылки на проверенные записи знания переносятся вместе
    # с версией. Шаблон их не читает: на клиентской странице источник знания
    # показан состоянием, а не идентификатором записи.
    knowledge_refs: list[dict] = []
    refs: list[str] = []


class ObjectRow(Strict):
    label: str
    note: str = ""
    basis_for_split: str = ""
    versions: list[Version] = []


class Conflict(Strict):
    title: str
    text: str
    refs: list[str] = []


class SurveyRow(Strict):
    what: str
    how: str
    threshold: str = ""
    check: Optional[bool] = None


class ProtectionRow(Strict):
    ai: Optional[str] = None
    cls: Optional[str] = None
    why: str = ""
    limit: str = ""


class EconomicsRow(Strict):
    name: str
    value: str
    basis: str = ""


class Economics(Strict):
    rows: list[EconomicsRow] = []
    note: str = ""


class NotDamage(Strict):
    found: bool
    text: str = ""


class Gaps(Strict):
    lead: str = ""
    items: list[str] = []


class ConfidenceLadderRow(Strict):
    flag: Optional[str] = None
    name: str
    effort: str
    gain: int
    total_after: int


class ConfidenceTableRow(Strict):
    flag: Optional[str] = None
    name: str
    weight: int
    got: int
    basis: str = ""


class ConsistencyRow(Strict):
    check: str
    result: str
    text: str = ""


class CheckedAbsentRow(Strict):
    what: str
    why: Optional[str] = None
    where: Optional[str] = None
    note: Optional[str] = None


class NotCheckedRow(Strict):
    what: str
    why: Optional[str] = None


class Photo(Strict):
    id: str
    cap: str = ""
    src: Optional[str] = None


class Outcome(Strict):
    """cases/<id>/outcome.json (TASK_outcome_and_health.md, блок A3) –
    обратная связь от отправителя кейса по итогу поездки/обработки, не
    часть case.json/PDF. leading_version/leading_version_probability –
    снимок ведущей версии на момент ОТВЕТА (outcome.leading_version_snapshot),
    не пересчитывается задним числом."""
    schema_id: Literal["agro.outcome/v1.0"] = Field(
        default=OUTCOME_SCHEMA, alias="schema"
    )
    verdict: Literal["confirmed", "different", "partial", "unknown"]
    actual_diagnosis: Optional[StrictStr] = None
    verification_method: Optional[
        Literal["field", "dissection", "lab", "agronomist", "other"]
    ] = None
    comment: Optional[StrictStr] = None
    responder_user_id: StrictInt
    responded_at: StrictStr
    leading_version: Optional[StrictStr] = None
    leading_version_probability: Optional[
        Annotated[StrictInt, Field(ge=0, le=100)]
    ] = None


class PlantHealthRow(Strict):
    """Состояние компонента растения (R10-H5-B). Числового индекса нет."""

    component: str
    status: str
    refs: list[str] = []
    uncertainty: str = ""
    missing: str = ""


class AgronomicRow(Strict):
    """Строка домена питания или управления посевом (R10-H5-B)."""

    domain: str
    objective: str = ""
    action: str = ""
    evidence_refs: list[str] = []
    timing: str = ""
    prerequisites: str = ""
    limitations: str = ""
    status: str
    src: Optional[str] = None
    # R10-KNOWLEDGE-P1, та же причина, что у версии объекта.
    knowledge_refs: list[dict] = []


class FieldCondition(Strict):
    """Состояние посева. Считает код (field_condition.py), не модель.

    `scope` всегда говорит, что осмотрены отобранные кадры, а не поле целиком.
    """

    status: str
    scope: str
    mode: Optional[str] = None
    basis_codes: list[str] = []
    observation_refs: list[str] = []
    # R10-H5-E: отклонения, отмеченные первым проходом и ничем не оспоренные,
    # с разделённым происхождением – увидено в кадре против заявленного
    # хозяйством. `contradicted_refs` – противоположные прочтения одного
    # локуса: видимы, но ни одна сторона не выигрывает (field_condition.py).
    deviation_refs: list[str] = []
    observed_deviation_refs: list[str] = []
    reported_deviation_refs: list[str] = []
    contradicted_refs: list[str] = []
    conflict_refs: list[str] = []


class FieldRef(Strict):
    """Заявленный отправителем идентификатор поля (решение владельца B2).

    Живёт только на стороне А: приходит из `intake.md`, ни в `extraction`,
    ни в `reasoning` не попадает и модели не показывается.
    """

    value: str
    source: str
    provenance: str


class Case(Strict):
    meta: Meta
    verdict: Verdict
    farm: Farm
    owner_treatment_history: Optional[OwnerTreatmentHistory] = None
    crop: list[CropRow] = []
    observed: Observed
    harvest_readiness: Optional[HarvestReadiness] = None
    yield_potential: Optional[YieldPotential] = None
    vegetation: Optional[Vegetation] = None
    quality_protocol: list[QualityProtocolRow] = []
    objects: list[ObjectRow] = []
    conflicts: list[Conflict] = []
    survey: list[SurveyRow] = []
    protection: list[ProtectionRow] = []
    protection_note: str = ""
    technology: list[str] = []
    economics: Economics
    not_damage: NotDamage
    donts: list[str] = []
    gaps: Gaps
    confidence_ladder: list[ConfidenceLadderRow] = []
    confidence_table: list[ConfidenceTableRow] = []
    consistency: list[ConsistencyRow] = []
    client_note: list[str] = []
    checked_absent: list[CheckedAbsentRow] = []
    not_checked: list[NotCheckedRow] = []
    photos: list[Photo] = []
    footer: str = ""
    omitted_sections: list[str] = []
    # R10-H5-B. Необязательны: кейсы, собранные до этого пакета, читаются
    # без миграции и рендерятся прежним путём.
    field_condition: Optional[FieldCondition] = None
    field_ref: Optional[FieldRef] = None
    plant_health: list[PlantHealthRow] = []
    nutrition: list[AgronomicRow] = []
    agronomy: list[AgronomicRow] = []
