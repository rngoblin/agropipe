#!/usr/bin/env python3
"""Версионированные структурные контракты промежуточных artifacts.

Модуль не содержит агрономической логики. Он проверяет JSON envelope,
вложенные типы и version до передачи данных существующим semantic checkers
и domain consumers.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Mapping, TypeVar

from typing_extensions import TypeAliasType

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from survey_timing import (
    SUPPORTED_SURVEY_TIMING_SCHEMAS,
    SURVEY_TIMING_SCHEMA_V1_0,
    GeoSurveyTimingV1,
    SurveyTimingV1,
)
from template.case_schema import Case, Outcome


EXTRACTION_SCHEMA = "agro.extraction/v2.0"
GEO_SCHEMA = "agro.geo/v1.0"
WEATHER_SCHEMA = "agro.weather/v1.0"
CROPCALC_SCHEMA = "agro.cropcalc/v1.0"
VEGETATION_SCHEMA = "agro.vegetation/v1.0"
SCORE_SCHEMA = "agro.score/v1.0"
REASONING_SCHEMA = "agro.reasoning/v2.0"
OUTBOUND_SCHEMA = "agro.outbound/v1.0"
OUTCOME_SCHEMA = "agro.outcome/v1.0"
CASE_SCHEMA = "0.1"


class ArtifactContractError(ValueError):
    """Controlled parse or structural validation error at an artifact boundary."""


class UnsupportedArtifactVersion(ArtifactContractError):
    """The document declares a schema version this code does not support."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)


Number = StrictInt | StrictFloat
ConfidenceValue = Annotated[Number, Field(ge=0, le=1)]
Probability = Annotated[StrictInt, Field(ge=0, le=100)]
ScoreValue = Annotated[StrictInt, Field(ge=0, le=100)]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]
# Регионы допуска. Две нумерации сайта, см. regions.py и TAILS.md 25.09:
# перечни сортов и региональные уточнения знают 1–12, таблица субъектов 1–13.
RegionNumber = Annotated[StrictInt, Field(ge=1, le=12)]
SubjectRegionNumber = Annotated[StrictInt, Field(ge=1, le=13)]
Source = Literal["photo", "voice", "text", "geo", "exif", "inferred"]
ComponentSource = Literal[
    "photo", "voice", "text", "geo", "exif", "inferred", "cropcalc"
]
PartialFlag = Literal["full", "partial", "minimal", "none"] | StrictBool | None

# Observation identities are provider-authored cross-reference keys. Keep the
# syntax finite and shared by every field that points at an observation; the
# semantic checker still verifies that a referenced ID exists in this output.
OBSERVATION_REFS = tuple(f"obs_{index:02d}" for index in range(1, 100))
ObservationRef = TypeAliasType("ObservationRef", Literal[*OBSERVATION_REFS])


def _require_iso_date(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("must be an ISO date in YYYY-MM-DD format") from exc
    return value


def _require_iso_datetime(value: str) -> str:
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("must be an ISO datetime") from exc
    return value


class Fact(StrictModel):
    value: StrictStr | Number | None
    confidence: ConfidenceValue
    source: Source | None

    @model_validator(mode="after")
    def source_matches_value(self):
        if self.value is None and self.source is not None:
            raise ValueError("null value requires null source")
        if self.value is not None and self.source is None:
            raise ValueError("non-null value requires source")
        return self


class SuppressedIdentityFact(StrictModel):
    """An identity-capable extraction slot that must stay empty on Server B."""

    value: None
    confidence: Literal[0]
    source: None


class DateFact(Fact):
    value: StrictStr | None

    _validate_date = field_validator("value")(_require_iso_date)


class CropFact(Fact):
    value: StrictStr | None
    latin: StrictStr | None
    basis: StrictStr


class PhaseFact(Fact):
    value: StrictStr | None
    bbch: StrictStr | None
    memory: StrictBool
    basis: StrictStr


class BasisFact(Fact):
    value: StrictStr | None
    basis: StrictStr


class HarvestTargetFact(Fact):
    value: Literal["зерно", "силос", "семена"] | None


class TreatmentFact(Fact):
    what: StrictStr
    value: StrictStr | Number | None
    note: StrictStr | None = None


class ExtractionTiming(StrictModel):
    date_survey: DateFact
    date_intake: DateFact
    lag_days: StrictInt | None


class Identification(StrictModel):
    crop: CropFact
    phase: PhaseFact
    cultivar: Fact
    region: Fact
    stand_state: BasisFact


class FieldContext(StrictModel):
    farm: SuppressedIdentityFact
    field: SuppressedIdentityFact
    area_ha: Fact
    sowing_date: DateFact
    predecessor: Fact
    harvest_target: HarvestTargetFact | None = None
    treatments: list[TreatmentFact | StrictStr]


class StoredFieldContext(FieldContext):
    """Backward-compatible A-side representation of an accepted extraction.

    Historical v2.0 artifacts may contain identity-capable farm/field facts.
    New provider output never uses this model: ``ExtractionV2`` remains the
    strict Responses API contract and result privacy still fails closed.
    """

    farm: Fact
    field: Fact


class LegacyMediaMeta(StrictModel):
    photo_count: NonNegativeInt
    video_count: NonNegativeInt
    audio_present: StrictBool
    exif_stripped: StrictBool | None
    geo_in_exif: StrictBool | None
    note: StrictStr


class ExtractionCount(StrictModel):
    what: StrictStr
    value: Number
    unit: StrictStr | None
    metric: Literal[
        "густота",
        "озернённость",
        "рядов_зерна",
        "зёрен_в_ряду",
        "продуктивных_стеблей",
        "зёрен_в_колосе",
        "масса_1000",
        "диаметр_корзинки",
        "длина_початка",
        "иное",
    ]
    how: StrictStr
    source: Source


ImageSlot = Literal[
    "БУМАЖКА",
    "ПОЛЕ",
    "РЯДОК",
    "РАСТЕНИЕ",
    "ВПЛОТНУЮ",
    "ИЗНАНКА",
    "РАЗЛОМ",
    "ЛИНЕЙКА",
    "РАМКА",
    "без_слота",
]


CanonicalFrameFilename = Annotated[
    StrictStr,
    Field(
        pattern=r"^(?:paper|field|row|plant|close|back|split|ruler|frame|\d{3}|img_\d{2}|media_\d{3})\.jpg$"
    ),
]


class Frame(StrictModel):
    slot: ImageSlot
    file: CanonicalFrameFilename
    usable: StrictBool
    quality_note: StrictStr
    scale_reference: StrictStr | None
    persons_in_frame: StrictBool
    contains: list[ObservationRef]


class StoredFrame(Frame):
    """A-side frame after canonical B names are reconciled to local media."""

    file: StrictStr


class ObservationSize(StrictModel):
    value: StrictStr | None
    scale_reference: StrictStr | None


class ObservationCount(StrictModel):
    value: Number | None
    unit: StrictStr | None
    note: StrictStr


# R10-H5-E. Анатомический масштаб осмотренного объекта – машинный ключ рядом с
# прозой `location`, ровно как `counts[].metric` рядом с `what`. Первый проход
# заявляет, что осмотрел, а не к какому разделу документа это относится:
# перевод локуса в компоненты растения – детерминированная таблица
# `plant_components.COMPONENTS_BY_LOCUS`, а не знание модели.
OBSERVATION_LOCI = (
    "лист",
    "стебель",
    "корень",
    "генеративный_орган",
    "растение_целиком",
    "рядок_массив",
    "объект_на_растении",
    "почва_поверхность",
)
# Полярность: видимое отличие признака, не причина и не состояние массива.
POLARITY_VALUES = ("отклонение", "норма", "неоднозначно")
# Вид сравнения объявляется структурно, поэтому «отклонение от нормы» не
# является обоснованием: поле сравнения обязано сказать, с чем и в чём отличие.
COMPARISON_KINDS = (
    "ожидаемый_вид",
    "соседние_объекты_в_кадре",
    "другая_часть_того_же_объекта",
    "сравнение_невозможно",
)
# Перечень компонентов растения – единственный источник и для контракта второго
# прохода, и для таблицы соответствия (`plant_components`).
PLANT_HEALTH_COMPONENTS = (
    "лист",
    "корневая_система",
    "рост_и_развитие",
    "выровненность_посева",
    "фитосанитарное_состояние",
)


class ObservationPolarity(StrictModel):
    """Отличается ли увиденное от того, как этот признак выглядит без отличия.

    Не причина, не патология, не физиологическое расстройство, не тяжесть, не
    площадь и не состояние массива. `feature` называет видимый признак,
    `comparison` – с чем сравнено и в чём отличие; числовой оценки полярности
    в контракте нет и не предусмотрено.
    """

    value: Literal[*POLARITY_VALUES]
    feature: StrictStr
    comparison_kind: Literal[*COMPARISON_KINDS]
    comparison: StrictStr


class Observation(StrictModel):
    id: ObservationRef
    morphotype: Literal[
        "имаго_чешуекрылого",
        "гусеница",
        "яйцекладка_групповая",
        "яйцо_одиночное",
        "жук",
        "личинка_жука",
        "клоп",
        "тля",
        "трипс",
        "клещ",
        "муха_комар",
        "пятно_некроз",
        "пятно_хлороз",
        "налёт",
        "пустула",
        "объедание",
        "скелетирование",
        "минирование",
        "входное_отверстие",
        "увядание",
        "деформация",
        "полегание",
        "признак_спелости",
        "иное",
    ]
    what: StrictStr
    appearance: StrictStr
    location: StrictStr
    size: ObservationSize
    count: ObservationCount
    freshness: StrictStr | None
    frames: list[ImageSlot]
    confidence: ConfidenceValue
    source: Source
    note: StrictStr
    # R10-H5-E. Все три поля нулевые по умолчанию: артефакты до этого пакета
    # читаются без миграции, а выдумывать за них локус нельзя (правило 7).
    # Конвертер схемы провайдера всё равно переводит свойства в required
    # (llm_execution/openai_provider._schema_node), поэтому новый ответ обязан
    # их содержать, пусть и null.
    locus: Literal[*OBSERVATION_LOCI] | None = None
    # Заявление первого прохода, что запись об уже описанном объекте и признаке.
    # Пусто в обычном случае – одна запись на локус.
    same_locus_as: ObservationRef | None = None
    polarity: ObservationPolarity | None = None


class CheckedAbsent(StrictModel):
    what: StrictStr
    where: StrictStr
    note: StrictStr


class NotChecked(StrictModel):
    what: StrictStr
    why: StrictStr


class RawTension(StrictModel):
    a: ObservationRef
    b: ObservationRef
    fact: StrictStr
    note: StrictStr


class EvidenceFlags(StrictModel):
    photos_present: StrictBool
    angles_count: NonNegativeInt
    closeup_of_affected_organ: StrictBool
    overview_for_distribution: PartialFlag
    comment_present: PartialFlag
    crop_identified: StrictBool
    phase_identified: StrictBool
    geo_present: StrictBool
    farm_field_identified: StrictBool
    survey_date_known: StrictBool
    counts_provided: StrictBool
    field_history_provided: StrictBool
    underside_examined: StrictBool
    lab_confirmation: StrictBool


class ExtractionV2(StrictModel):
    schema_id: Literal["agro.extraction/v2.0"] = Field(alias="schema")
    event_type: Literal[
        "обращение", "плановый_осмотр", "демоучасток", "оценка_состояния"
    ]
    timing: ExtractionTiming
    identification: Identification
    field_context: FieldContext
    counts: list[ExtractionCount] = Field(default_factory=list)
    frames: list[Frame]
    observations: list[Observation]
    checked_absent: list[CheckedAbsent]
    not_checked: list[NotChecked]
    raw_tensions: list[RawTension]
    evidence_flags: EvidenceFlags
    gaps: list[StrictStr]
    followup_question: StrictStr
    media_meta: LegacyMediaMeta | None = None


class StoredExtractionV2(ExtractionV2):
    """Durable A artifact contract, including immutable pre-hardening v2.0 rows."""

    field_context: StoredFieldContext
    frames: list[StoredFrame]


class GeoV1(GeoSurveyTimingV1):
    schema_id: Literal["agro.geo/v1.0"] = Field(alias="schema")
    lat: Number | None
    lon: Number | None
    precision: Literal["точная", "заявленная", "район", "нет"]
    source: Literal["photo_exif", "exif", "geo_attachment", "geocode"] | None
    note: StrictStr

    # Регион допуска кейса (решение владельца 25.09, пункт 5). Разрешается из
    # текста intake.md по таблице субъектов и сверяется с извлечением. Живёт
    # здесь, а не в score.json, потому что geo.json на B не едет: наружу уходит
    # только номер. Поля необязательны – кейсы, собранные до этой правки, их
    # не несут.
    #
    # `region_number` – номер таблицы субъектов, 1–13, как на сайте;
    # `region_listing_number` – он же после схлопывания, 1–12, для
    # сопоставления с сортами и региональными уточнениями.
    region_subject: StrictStr | None = None
    region_number: SubjectRegionNumber | None = None
    region_listing_number: RegionNumber | None = None
    region_candidates: list[StrictStr] | None = None
    region_source: Literal["intake", "extraction"] | None = None
    region_matches_extraction: StrictBool | None = None
    matched_name: StrictStr | None = None

    @model_validator(mode="after")
    def coordinates_match_precision(self):
        no_coordinates = self.lat is None and self.lon is None
        if self.precision == "нет":
            if not no_coordinates or self.source is not None:
                raise ValueError("precision 'нет' requires null coordinates and source")
        elif self.lat is None or self.lon is None or self.source is None:
            raise ValueError("resolved coordinates require lat, lon and source")
        if self.lat is not None and not -90 <= self.lat <= 90:
            raise ValueError("lat must be between -90 and 90")
        if self.lon is not None and not -180 <= self.lon <= 180:
            raise ValueError("lon must be between -180 and 180")
        return self


class WeatherDay(StrictModel):
    date: StrictStr
    tmax_c: Number
    tmin_c: Number
    source: StrictStr
    model: StrictStr

    _validate_date = field_validator("date")(_require_iso_date)


class WeatherV1(StrictModel):
    schema_id: Literal["agro.weather/v1.0"] = Field(alias="schema")
    lat: Number
    lon: Number
    start_date: StrictStr
    end_date: StrictStr
    complete: StrictBool
    days: list[WeatherDay]
    days_by_source: dict[StrictStr, NonNegativeInt]
    errors: list[StrictStr]
    attribution: StrictStr
    license_note: StrictStr
    requested_at: StrictStr

    _validate_start = field_validator("start_date")(_require_iso_date)
    _validate_end = field_validator("end_date")(_require_iso_date)
    _validate_requested = field_validator("requested_at")(_require_iso_datetime)

    @model_validator(mode="after")
    def validate_envelope(self):
        start = date.fromisoformat(self.start_date)
        end = date.fromisoformat(self.end_date)
        if end < start:
            raise ValueError("end_date must not be earlier than start_date")
        dates = [row.date for row in self.days]
        if dates != sorted(dates) or len(dates) != len(set(dates)):
            raise ValueError("days must be unique and sorted by date")
        if sum(self.days_by_source.values()) != len(self.days):
            raise ValueError("days_by_source must total the number of daily rows")
        if self.complete and len(self.days) != (end - start).days + 1:
            raise ValueError("complete weather must contain every requested day")
        return self


class YieldComponent(StrictModel):
    metric: StrictStr
    what: StrictStr
    value: Number
    unit: StrictStr | None
    source: ComponentSource


class YieldResult(StrictModel):
    status: Literal["рассчитан", "протокол", "не_построено"]
    range_kg_ha: Annotated[list[Number], Field(min_length=2, max_length=2)] | None
    components: list[YieldComponent]
    missing: list[StrictStr]
    assumptions: list[StrictStr]
    formula: StrictStr | None
    note: StrictStr

    @model_validator(mode="after")
    def range_matches_status(self):
        if self.status == "рассчитан" and self.range_kg_ha is None:
            raise ValueError("calculated yield requires range_kg_ha")
        if self.status != "рассчитан" and self.range_kg_ha is not None:
            raise ValueError("non-calculated yield requires null range_kg_ha")
        return self


class TemperatureLimit(StrictModel):
    date: StrictStr | None
    years_used: NonNegativeInt
    years_requested: NonNegativeInt
    incomplete_years: list[StrictStr]
    note: StrictStr


class VegetationResult(StrictModel):
    schema_id: Literal["agro.vegetation/v1.0"] = Field(alias="schema")
    status: Literal["рассчитан", "протокол"]
    gdd: Number | None
    maturity_group: StrictStr | None
    days_to_maturity_range: Annotated[
        list[NonNegativeInt], Field(min_length=2, max_length=2)
    ] | None
    temperature_limit: TemperatureLimit | None
    harvest_window: StrictStr | None
    limited: StrictBool
    assumptions: list[StrictStr]
    missing: list[StrictStr]
    note: StrictStr


class CropcalcV1(StrictModel):
    schema_id: Literal["agro.cropcalc/v1.0"] = Field(alias="schema")
    crop_family: Literal["подсолнечник", "кукуруза", "колосовые"] | None
    yield_: YieldResult = Field(alias="yield")
    vegetation: VegetationResult


# ------------------------------------------------------------------ справочник
# Справочник культуры – единственный вход конвейера, который заполняет человек,
# а не порождает код, и до пакета 0 единственный без структурной проверки
# (TASK_crop_expansion.md, находки 1 и 2). Поля `schema` он не несёт и не
# версионируется: проверяется состав разделов и типы тех значений, которые
# читает код, а не version boundary.
#
# Два ключа обязательны, потому что код обращается к ним напрямую:
# `base_temp_c` (CROPCALC.calc_vegetation) и `maturity_groups`
# (CROPCALC.maturity_group_for). Остальные разделы читает только модель, они
# уезжают ей файлом целиком – их наличие не проверяется, а состав закрыт,
# чтобы опечатка в имени раздела не прошла молча мимо и кода, и модели.
#
# Раздела `cultivars` здесь больше нет (решение владельца 24.09): таблица
# сортов переехала в `cultivars/<слаг>.yaml`, потому что справочник уходит
# модели в пакет целиком, а таблицу читает только код на стороне A. Ключ стал
# неизвестным разделом и даёт отказ – намеренно, чтобы заполненная по привычке
# таблица в справочнике не осталась незамеченной.

REFBOOK_STRUCTURE = "refbook structure v1"
KNOWLEDGE_SOURCE_SCHEMA = "agro.knowledge_source/v1.0"
KNOWLEDGE_REVIEW_SCHEMA = "agro.knowledge_review/v1.0"

# R10-KNOWLEDGE-P1. Проверка знания адресуется парой (knowledge_set, item_id):
# набор – это файл справочника культуры (`refbook:corn`), позже профиль
# культуры (`profile:…`); элемент – запись внутри него, несущая свой item_id.
# Синтаксис закрыт, чтобы ссылка из ответа модели была проверяемой, а не
# свободным текстом.
KnowledgeItemId = Annotated[StrictStr, Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")]
KnowledgeSetId = Annotated[StrictStr, Field(pattern=r"^refbook:[a-z][a-z0-9_]{1,31}$")]

# Что именно разрешает проверка. Перечень закрыт, и в нём намеренно НЕТ
# назначения препарата, нормы расхода и порога вредоносности: проверенный
# агрономический факт не становится разрешённым назначением (решение R09 и
# R10-A §9). Эти возможности появятся только со своим контрактом (R10-D).
APPROVED_USES = (
    "calculation",
    "phase_reference",
    "harvest_readiness",
    "diagnostic_reasoning",
    "nutrition_recommendation",
    "crop_management_recommendation",
    "survey_method",
)
SOURCE_KINDS = (
    "official_registry",
    "standard",
    "textbook",
    "manufacturer_doc",
    "field_trial",
)
LOCATOR_SCHEMES = ("page", "section", "clause", "table_row", "figure")


class KnowledgeRef(StrictModel):
    """Ссылка утверждения второго прохода на конкретную запись знания."""

    knowledge_set: KnowledgeSetId
    item_id: KnowledgeItemId


class KnowledgeSource(StrictModel):
    """Документ-источник. Наличие источника допуском не является: нужна
    запись о проверке, которая на него ссылается."""

    source_id: Annotated[StrictStr, Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")]
    kind: Literal[*SOURCE_KINDS]
    title: StrictStr
    publisher: StrictStr
    edition: StrictStr
    document_date: StrictStr | None = None
    locator_scheme: Literal[*LOCATOR_SCHEMES]
    canonical_url: StrictStr | None = None
    local_snapshot_uri: StrictStr | None = None
    content_sha256: StrictStr | None = None
    access_note: StrictStr = ""

    _validate_document_date = field_validator("document_date")(_require_iso_date)

    @model_validator(mode="after")
    def snapshot_requires_digest(self):
        if self.local_snapshot_uri and not self.content_sha256:
            raise ValueError("local_snapshot_uri requires content_sha256")
        return self


class KnowledgeSourceRegistry(StrictModel):
    source_schema: Literal[KNOWLEDGE_SOURCE_SCHEMA]
    sources: list[KnowledgeSource] = Field(default_factory=list)

    @model_validator(mode="after")
    def source_ids_do_not_repeat(self):
        identifiers = [row.source_id for row in self.sources]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("source_id повторяется в реестре источников")
        return self


class KnowledgeReviewRecord(StrictModel):
    """Проверка одной записи знания.

    Пустые `locator`, `reviewed_claim`, `rationale` схемой не запрещены, а
    отвергаются резолвером (`knowledge_review`): схема отвечает за форму,
    допуск – за смысл, как и везде в этом конвейере.
    """

    item_id: KnowledgeItemId
    record_sha256: Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    source_id: StrictStr
    locator: StrictStr
    reviewed_claim: StrictStr
    reviewer: StrictStr
    reviewed_at: StrictStr
    decision: Literal["approved", "rejected"]
    approved_uses: list[Literal[*APPROVED_USES]] = Field(default_factory=list)
    rationale: StrictStr = ""
    expires_at: StrictStr | None = None

    _validate_reviewed_at = field_validator("reviewed_at")(_require_iso_date)
    _validate_expires_at = field_validator("expires_at")(_require_iso_date)


class KnowledgeReviewManifest(StrictModel):
    review_schema: Literal[KNOWLEDGE_REVIEW_SCHEMA]
    knowledge_set: KnowledgeSetId
    records: list[KnowledgeReviewRecord] = Field(default_factory=list)


class RefbookMaturityGroup(StrictModel):
    """Границы суммы эффективных температур одной группы спелости.

    `days_to_maturity_range()` читает `group["gdd_min"]` и `group["gdd_max"]`
    прямым обращением – это тот же `KeyError` одной строкой дальше, что и у
    `base_temp_c`, и закрывается здесь же.
    """

    gdd_min: Number
    gdd_max: Number
    src: StrictStr | None = None
    note: StrictStr | None = None
    # R10-KNOWLEDGE-P1: идентификатор проверяемой записи. Необязателен –
    # запись без него непроверяема, и это нормальное состояние. Остальные
    # разделы справочника нетипизированы, там ключ допустим без правки схемы.
    item_id: KnowledgeItemId | None = None

    @model_validator(mode="after")
    def bounds_are_ordered(self):
        if self.gdd_max < self.gdd_min:
            raise ValueError("gdd_max must not be lower than gdd_min")
        return self


# Фраза о базовом значении: обязательное поле уровня файла с фиксированной
# формулировкой (решение владельца 25.09, пункт 7). Сверяется дословно, а не
# «непустая строка»: иначе каждый новый справочник сказал бы это своими словами,
# и модель получала бы разные правила из разных файлов. Переносы строк не
# считаются: свёрнутый скаляр YAML расставляет их по своей ширине.
REFBOOK_REGIONAL_POLICY = (
    "Уточнения по регионам необязательны. Если для региона кейса уточнения нет, "
    "действует базовое значение, и в документе это называется прямо: «порог общий, "
    "региональное уточнение отсутствует»."
)


class RefbookRegional(StrictModel):
    """Региональное уточнение базового значения.

    Живёт вложенным списком внутри самой записи вредного объекта или порога, а
    не отдельным разделом: связь «уточнение к чему» тогда структурная, а не по
    имени, и потерять её нельзя.

    `src` обязателен наравне с остальным: уточнение без источника хуже
    отсутствующего, потому что выглядит проверенным.
    """

    regions: Annotated[list[RegionNumber], Field(min_length=1)]
    note: Annotated[StrictStr, Field(min_length=1)]
    src: Annotated[StrictStr, Field(min_length=1)]

    @model_validator(mode="after")
    def regions_do_not_repeat(self):
        if len(set(self.regions)) != len(self.regions):
            raise ValueError("регион указан в уточнении дважды")
        return self


class Refbook(StrictModel):
    base_temp_c: Number
    maturity_groups: dict[StrictStr, RefbookMaturityGroup]
    regional_policy: StrictStr

    # разделы для модели: код их не читает, содержание не проверяется
    crop: StrictStr | None = None
    latin: StrictStr | None = None
    harvest_targets: list[StrictStr] | None = None
    phases: list[dict[StrictStr, Any]] | None = None
    thresholds: list[dict[StrictStr, Any]] | None = None
    yield_components: dict[StrictStr, Any] | None = None
    quality_params: list[dict[StrictStr, Any]] | None = None
    pests: list[dict[StrictStr, Any]] | None = None
    needs_review: list[dict[StrictStr, Any]] | None = None

    @model_validator(mode="after")
    def regional_policy_is_the_fixed_wording(self):
        if " ".join(self.regional_policy.split()) != " ".join(
                REFBOOK_REGIONAL_POLICY.split()):
            raise ValueError(
                "regional_policy отличается от фиксированной формулировки; "
                "возьмите её из шаблона (artifact_contracts.REFBOOK_REGIONAL_POLICY)"
            )
        return self

    @model_validator(mode="after")
    def regional_refinements_are_well_formed(self):
        """Проверить `regional` там, где он встретился.

        Разделы для модели остаются нетипизированными намеренно: их содержание
        задаёт владелец. Но уточнения читает сопоставление по региону, поэтому
        их форма проверяется, где бы они ни стояли.
        """
        for section in ("pests", "thresholds"):
            for position, record in enumerate(getattr(self, section) or []):
                if not isinstance(record, dict) or "regional" not in record:
                    continue
                raw = record["regional"]
                where = f"{section}[{position}].regional"
                if not isinstance(raw, list) or not raw:
                    raise ValueError(
                        f"{where}: пустой или не список – уточнений либо нет вовсе, "
                        f"либо они перечислены; третьего состояния не бывает"
                    )
                claimed: dict[int, int] = {}
                for index, item in enumerate(raw):
                    if not isinstance(item, dict):
                        raise ValueError(f"{where}[{index}]: уточнение должно быть объектом")
                    try:
                        refinement = RefbookRegional.model_validate(item)
                    except ValidationError as error:
                        details = "; ".join(
                            ".".join(str(part) for part in problem["loc"]) + ": " + problem["msg"]
                            for problem in error.errors(include_url=False)
                        )
                        raise ValueError(f"{where}[{index}]: {details}") from error
                    for region in refinement.regions:
                        if region in claimed:
                            raise ValueError(
                                f"{where}: регион {region} заявлен дважды – "
                                f"уточнениями [{claimed[region]}] и [{index}]; "
                                f"какое из них действует, из файла не следует"
                            )
                        claimed[region] = index
        return self


# ------------------------------------------------------------- таблица сортов
# Отдельный от справочника файл: справочник уходит модели в пакет второго
# прохода целиком, таблица сортов читается только кодом на стороне A и в пакет
# не попадает (решение владельца 24.09). Поэтому и контракт у неё свой.
#
# `maturity_group` – обязательный ключ, допускающий `null`. Обязательность не
# даёт забыть поле при заполнении вручную; `null` позволяет положить таблицу
# до того, как владелец составит словарь «слово реестра -> ключ справочника».
# Пустое значение читается как «группа не определена»: вегетация остаётся
# протоколом, ровно как при отсутствии записи.

CULTIVARS_STRUCTURE = "cultivars table structure v1"

class CultivarEntry(StrictModel):
    registry_maturity: StrictStr
    maturity_group: StrictStr | None
    regions: list[RegionNumber]
    year: StrictInt | None = None
    code: StrictStr | None = None
    note: StrictStr | None = None


class CultivarsTable(StrictModel):
    crop: StrictStr
    source: StrictStr
    exported: StrictStr
    cultivars: dict[StrictStr, CultivarEntry]

    _validate_exported = field_validator("exported")(_require_iso_date)

    @model_validator(mode="after")
    def names_are_unique_after_normalisation(self):
        """Два ключа, неразличимые для поиска, – отказ, а не потеря записи.

        Поиск позиции идёт по нормализованному имени, поэтому «АВГУСТА» и
        «Августа» в одном файле неразличимы. Молча оставить одну запись
        значило бы потерять вторую.
        """
        from crop_domain import normalize_cultivar_name

        seen: dict[str, str] = {}
        for name in self.cultivars:
            key = normalize_cultivar_name(name)
            if key in seen:
                raise ValueError(
                    f"названия неразличимы после нормализации: «{seen[key]}» и "
                    f"«{name}» дают один ключ «{key}»"
                )
            seen[key] = name
        return self


# ---------------------------------------------------------- таблица субъектов
# Сопоставление «субъект РФ -> регион допуска». Читает только код на стороне A:
# в пакет второго прохода не попадает, как и таблица сортов.
#
# Номера здесь **дословно с сайта, 1–13**: в таблице субъектов Дальний Восток
# разделён на Северный (12) и Южный (13), а в перечнях сортов это один регион.
# Схлопывание делает regions.collapse_to_listing_region и только при
# сопоставлении (TAILS.md, 25.09).

SUBJECTS_STRUCTURE = "subjects table structure v1"

class SubjectEntry(StrictModel):
    region: SubjectRegionNumber
    region_name: StrictStr


class SubjectsTable(StrictModel):
    source: StrictStr
    exported: StrictStr
    subjects: dict[StrictStr, SubjectEntry]

    _validate_exported = field_validator("exported")(_require_iso_date)


class ConfidenceFactor(StrictModel):
    flag: Literal[
        "photos_present",
        "angles_count",
        "closeup_of_affected_organ",
        "overview_for_distribution",
        "comment_present",
        "crop_identified",
        "phase_identified",
        "geo_present",
        "farm_field_identified",
        "survey_date_known",
        "counts_provided",
        "field_history_provided",
        "underside_examined",
        "lab_confirmation",
    ] | None = None
    name: StrictStr
    weight: NonNegativeInt
    got: NonNegativeInt
    basis: StrictStr


class ScoreCap(StrictModel):
    reason: Literal["crop_not_identified", "phase_not_identified"]
    max_score: ScoreValue
    applied: StrictBool


class ConfidenceScore(StrictModel):
    score: ScoreValue
    band: StrictStr
    rows: list[ConfidenceFactor]
    conditional_only: StrictBool
    caps: list[ScoreCap] = Field(default_factory=list)


class ScoreApplicability(SurveyTimingV1):
    level: Literal["актуально", "справочно", "недействительно", "не определена"]
    lag_days: StrictInt | None
    mobile: StrictBool
    note: StrictStr


class ScoreProvenance(StrictModel):
    producer: Literal["reasoning/SCORE.py"] = "reasoning/SCORE.py"
    method: Literal["deterministic_weights_v1"] = "deterministic_weights_v1"


class ScoreV1(StrictModel):
    schema_id: Literal["agro.score/v1.0"] = Field(alias="schema")
    confidence: ConfidenceScore
    applicability: ScoreApplicability
    provenance: ScoreProvenance = Field(default_factory=ScoreProvenance)

    # Подключён ли справочник культуры (TASK_crop_expansion.md, Р6, пункт 3).
    # Три состояния, решение владельца 22.09: True – подключён, False – нет,
    # отсутствует – неизвестно. Последнее бывает только у артефактов, собранных
    # до этой правки: SCORE.py ставит признак всегда. Поле необязательное
    # именно ради старых артефактов – эталоны и кейсы не переписываются.
    #
    # Признак служебный, не содержание: выводится из имени культуры и наличия
    # файла в репозитории, данных клиента не несёт. Едет провайдеру внутри
    # score.json, новой роли артефакта не появляется.
    refbook_attached: StrictBool | None = None

    # Номер региона допуска кейса, уже схлопнутый в нумерацию перечней, 1–12
    # (решение владельца 25.09, пункт 5). Служебное поле: наружу уходит только
    # номер, название субъекта остаётся в geo.json, который на B не едет.
    # Необязательное – кейсы, собранные раньше, его не несут.
    region_number: RegionNumber | None = None


class ReasoningVerdict(StrictModel):
    diagnosis: StrictStr
    risk: StrictStr
    action: StrictStr
    window: StrictStr


class ReasoningCropRow(StrictModel):
    param: StrictStr
    value: StrictStr | None
    basis: StrictStr
    src: StrictStr | None


class ReasoningObserved(StrictModel):
    left: list[StrictStr]
    right: list[StrictStr]


class Hypothesis(StrictModel):
    name: StrictStr
    sub: StrictStr = ""
    p: Probability
    pro: StrictStr
    contra: StrictStr
    distinguish: StrictStr
    hold_reason: StrictStr = ""
    src: Literal["refbook", "memory"]
    refs: list[StrictStr] = Field(default_factory=list)
    # R10-KNOWLEDGE-P1. Необязательно: старые reasoning.json читаются без
    # миграции. `src: refbook` без проверенной ссылки допуском не становится –
    # это проверяет CHECK_REASONING, а не схема.
    knowledge_refs: list[KnowledgeRef] = Field(default_factory=list)


class ReasoningObject(StrictModel):
    label: StrictStr
    note: StrictStr
    basis_for_split: StrictStr
    versions: list[Hypothesis]


class ReasoningConflict(StrictModel):
    title: StrictStr
    text: StrictStr
    refs: list[StrictStr]


class ConsistencyCheck(StrictModel):
    check: StrictStr
    result: StrictStr
    text: StrictStr


class SurveyRecommendation(StrictModel):
    what: StrictStr
    how: StrictStr
    threshold: StrictStr
    check: StrictBool


class PlantHealthComponent(StrictModel):
    """Состояние одного компонента растения – вопрос 2 продукта (R10-H5-B).

    Перечень компонентов закрыт, статусы закрыты. `CONFIRMED_PROBLEM` в списке
    намеренно отсутствует: решение владельца B1 – подтверждённые диагнозы не
    вводятся, пока в контракте нет привязанного к источнику подтверждения
    причины (то же основание, что держит `established = false` в R09.1).
    Статус, которого нет в схеме, модель не может выдать ни при каком промпте.

    Числового индекса здоровья нет и не предусмотрено: качественное наблюдение
    не превращается в балл без проверенной методики.
    """

    component: Literal[*PLANT_HEALTH_COMPONENTS]
    status: Literal["NO_DEVIATION_OBSERVED", "DEVIATION_OBSERVED", "NOT_ASSESSED"]
    refs: list[ObservationRef]
    uncertainty: StrictStr
    missing: StrictStr


class AgronomicRecommendation(StrictModel):
    """Строка домена питания или управления посевом (R10-H5-B).

    Домены разделены физически: защита живёт в `protection` со своими
    правилами R09, диагностика – в `survey`, здесь только питание и
    управление посевом.

    `ACTIONABLE` в перечне намеренно отсутствует. Безусловное назначение
    требует проверенных знаний по культуре, фазе, сроку и условиям, а
    раздела питания в справочниках пока нет вовсе (`refbook/*.yaml`).
    Выдавать его из памяти модели запрещено, поэтому статуса, которым это
    можно было бы сделать, в контракте нет. Он появится вместе с проверенным
    профилем культуры, отдельным пакетом.
    """

    domain: Literal["питание", "управление_посевом"]
    objective: StrictStr
    action: StrictStr
    evidence_refs: list[ObservationRef]
    timing: StrictStr
    prerequisites: StrictStr
    limitations: StrictStr
    status: Literal[
        "CONDITIONAL",
        "INVESTIGATE",
        "NOT_RECOMMENDED",
        "INSUFFICIENT_EVIDENCE",
    ]
    src: Literal["refbook", "memory"]
    # R10-KNOWLEDGE-P1, та же необязательность и та же проверка допуска, что у
    # версии объекта: ссылка на проверенную запись знания, не на файл.
    knowledge_refs: list[KnowledgeRef] = Field(default_factory=list)


class ProtectionRecommendation(StrictModel):
    ai: Annotated[StrictStr, Field(min_length=1)] | None
    cls: Annotated[StrictStr, Field(min_length=1)] | None
    why: StrictStr
    limit: StrictStr

    @model_validator(mode="after")
    def ingredient_and_class_are_both_present_or_absent(self):
        if (self.ai is None) != (self.cls is None):
            raise ValueError("protection ai and cls must both be present or both be null")
        return self


class ReasoningGaps(StrictModel):
    lead: StrictStr
    items: list[StrictStr]


class EconomicsRow(StrictModel):
    name: StrictStr
    value: StrictStr
    basis: StrictStr = ""


class ReasoningEconomics(StrictModel):
    rows: list[EconomicsRow]
    note: StrictStr


class NotDamage(StrictModel):
    found: StrictBool
    text: StrictStr


class QualityProtocolRow(StrictModel):
    param: StrictStr
    how: StrictStr
    samples: StrictStr
    term: StrictStr
    decides: StrictStr


class ReasoningYieldPotential(StrictModel):
    status: Literal["рассчитан", "протокол"]
    range: StrictStr
    note: StrictStr


class ReasoningVegetation(StrictModel):
    status: Literal["рассчитан", "протокол"]
    gdd: Number | None
    maturity_group: StrictStr | None
    days_to_maturity_range: Annotated[
        list[NonNegativeInt], Field(min_length=2, max_length=2)
    ] | None
    temperature_limit_date: StrictStr | None
    limited: StrictBool
    harvest_window: StrictStr | None
    assumptions: list[StrictStr]
    note: StrictStr


class HarvestReadiness(StrictModel):
    target: Literal["силос", "зерно", "семена"] | None
    ready: StrictBool | None
    window: StrictStr | None
    basis: StrictStr | None


class ReasoningV2(StrictModel):
    schema_id: Literal["agro.reasoning/v2.0"] = Field(alias="schema")
    verdict: ReasoningVerdict
    crop: list[ReasoningCropRow]
    observed: ReasoningObserved
    objects: list[ReasoningObject]
    conflicts: list[ReasoningConflict]
    consistency: list[ConsistencyCheck]
    survey: list[SurveyRecommendation]
    protection: list[ProtectionRecommendation]
    protection_note: StrictStr
    technology: list[StrictStr]
    donts: list[StrictStr]
    gaps: ReasoningGaps
    economics: ReasoningEconomics
    client_note: list[StrictStr]
    not_damage: NotDamage
    quality_protocol: list[QualityProtocolRow] = Field(default_factory=list)
    yield_potential: ReasoningYieldPotential | None = None
    vegetation: ReasoningVegetation | None = None
    harvest_readiness: HarvestReadiness | None = None
    # R10-H5-B, вопросы 2 и 3 продукта. Списки, а не отдельные узлы: пустой
    # список – законное состояние «оценить нечем». Значения по умолчанию
    # делают старые reasoning.json читаемыми без миграции; на стороне
    # провайдера schema-конвертер всё равно переводит поля в required
    # (llm_execution/openai_provider._schema_node), поэтому новый ответ обязан
    # их содержать, пусть и пустыми.
    plant_health: list[PlantHealthComponent] = Field(default_factory=list)
    nutrition: list[AgronomicRecommendation] = Field(default_factory=list)
    agronomy: list[AgronomicRecommendation] = Field(default_factory=list)

    @model_validator(mode="after")
    def no_treatment_marker_is_unambiguous(self):
        inactive = [row for row in self.protection if row.ai is None]
        active = [row for row in self.protection if row.ai is not None]
        if inactive and active:
            raise ValueError(
                "explicit no-treatment marker cannot be mixed with active protection rows"
            )
        if len(inactive) > 1:
            raise ValueError("at most one explicit no-treatment marker is allowed")
        return self


class OutboundWeatherSummary(StrictModel):
    schema_id: Literal["agro.weather/v1.0"] = Field(alias="schema")
    start_date: StrictStr
    end_date: StrictStr
    complete: StrictBool
    days: list[WeatherDay]
    days_by_source: dict[StrictStr, NonNegativeInt]
    sums: dict[StrictStr, Number] | None = None

    _validate_start = field_validator("start_date")(_require_iso_date)
    _validate_end = field_validator("end_date")(_require_iso_date)


class OutboundCount(StrictModel):
    value: Number
    unit: StrictStr | None
    note: StrictStr | None


class OutboundPhoto(StrictModel):
    id: StrictStr
    filename: StrictStr


class OutboundV1(StrictModel):
    schema_id: Literal["agro.outbound/v1.0"] = Field(alias="schema")
    case_id: StrictStr
    crop: StrictStr | None
    cultivar: StrictStr | None
    phase: StrictStr | None
    sowing_date: StrictStr | None
    predecessor: StrictStr | None
    season_treatments: StrictStr | None
    seeding_rate: StrictStr | None
    harvest_purpose: StrictStr | None
    counts: StrictStr | None
    region_oblast: StrictStr | None
    date_survey_claimed: StrictStr | None
    date_survey_source: Literal["intake"] | None
    date_survey_resolved: StrictStr | None
    date_survey_resolved_source: Literal["exif", "text"] | None
    date_survey_mismatch: StrictBool
    date_intake: StrictStr | None
    free_text: StrictStr | None
    counts_extraction: list[OutboundCount] | None
    weather: OutboundWeatherSummary | None
    cropcalc: CropcalcV1 | None
    photos: list[OutboundPhoto]

    @model_validator(mode="after")
    def validate_claimed_date_source(self):
        if self.date_survey_claimed is None and self.date_survey_source is not None:
            raise ValueError("null claimed survey date requires null source")
        if self.date_survey_claimed is not None and self.date_survey_source != "intake":
            raise ValueError("claimed survey date requires source 'intake'")
        if self.date_survey_resolved is None and self.date_survey_resolved_source is not None:
            raise ValueError("null resolved survey date requires null resolved source")
        if self.date_survey_resolved is not None and self.date_survey_resolved_source is None:
            raise ValueError("resolved survey date requires resolved source")
        if self.date_survey_mismatch and (
            self.date_survey_claimed is None
            or self.date_survey_resolved is None
            or self.date_survey_resolved_source != "exif"
        ):
            raise ValueError("survey date mismatch requires claimed and EXIF-resolved dates")
        if not re.fullmatch(r"case_[0-9A-F]{6}", self.case_id):
            raise ValueError("case_id must be a pseudonymous case_XXXXXX token")
        return self


ModelT = TypeVar("ModelT", bound=BaseModel)


def _validation_message(
    artifact: str, source: str, schema: str, error: ValidationError
) -> str:
    details = []
    for item in error.errors(include_url=False):
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        details.append(f"{location}: {item['msg']}")
    return (
        f"{artifact} {source} does not match {schema}: "
        + "; ".join(details)
    )


def _read_json_object(path: str | Path, artifact: str) -> tuple[dict[str, Any], str]:
    source = str(path)
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ArtifactContractError(f"cannot read {artifact} {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ArtifactContractError(
            f"cannot parse {artifact} {source}: line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"{artifact} {source} must be a JSON object")
    return payload, source


def _with_version(
    payload: Mapping[str, Any],
    artifact: str,
    supported: str,
    source: str,
    allow_missing_legacy: bool = False,
) -> dict[str, Any]:
    data = dict(payload)
    actual = data.get("schema")
    if actual is None and allow_missing_legacy:
        data["schema"] = supported
        return data
    if actual != supported:
        raise UnsupportedArtifactVersion(
            f"unsupported {artifact} schema in {source}: {actual!r}; supported: {supported!r}"
        )
    return data


def _validate(
    model: type[ModelT],
    payload: Mapping[str, Any],
    artifact: str,
    schema: str,
    source: str,
) -> dict[str, Any]:
    data = dict(payload)
    try:
        model.model_validate(data)
    except ValidationError as exc:
        raise ArtifactContractError(
            _validation_message(artifact, source, schema, exc)
        ) from exc
    return data


def validate_extraction(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "extraction", EXTRACTION_SCHEMA, source)
    return _validate(StoredExtractionV2, data, "extraction", EXTRACTION_SCHEMA, source)


def validate_provider_extraction(
    payload: Mapping[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    """Validate newly generated B output against the privacy-tight contract."""
    data = _with_version(payload, "extraction", EXTRACTION_SCHEMA, source)
    return _validate(ExtractionV2, data, "extraction", EXTRACTION_SCHEMA, source)


def load_extraction(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "extraction")
    return validate_extraction(payload, source)


def validate_geo(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "geo", GEO_SCHEMA, source, allow_missing_legacy=True)
    if "timing_schema" not in data:
        data["timing_schema"] = SURVEY_TIMING_SCHEMA_V1_0
    elif data["timing_schema"] not in SUPPORTED_SURVEY_TIMING_SCHEMAS:
        raise UnsupportedArtifactVersion(
            f"unsupported survey timing schema in {source}: "
            f"{data['timing_schema']!r}; supported: {SUPPORTED_SURVEY_TIMING_SCHEMAS!r}"
        )
    return _validate(GeoV1, data, "geo", GEO_SCHEMA, source)


def load_geo(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "geo")
    return validate_geo(payload, source)


def validate_weather(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "weather", WEATHER_SCHEMA, source)
    return _validate(WeatherV1, data, "weather", WEATHER_SCHEMA, source)


def load_weather(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "weather")
    return validate_weather(payload, source)


def validate_cropcalc(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "cropcalc", CROPCALC_SCHEMA, source)
    vegetation = data.get("vegetation")
    vegetation_schema = vegetation.get("schema") if isinstance(vegetation, dict) else None
    if vegetation_schema != VEGETATION_SCHEMA:
        raise UnsupportedArtifactVersion(
            f"unsupported vegetation schema in {source}: {vegetation_schema!r}; "
            f"supported: {VEGETATION_SCHEMA!r}"
        )
    return _validate(CropcalcV1, data, "cropcalc", CROPCALC_SCHEMA, source)


def load_cropcalc(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "cropcalc")
    return validate_cropcalc(payload, source)


def validate_refbook(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    """Структурная проверка справочника культуры.

    Вызывается из `CROPCALC.load_refbook()` сразу после разбора YAML, то есть
    до любого обращения к ключам. Справочник, не прошедший проверку, не
    доезжает ни до арифметики, ни до пакета второго прохода.

    Отсутствие файла справочника проверкой не считается: культура без
    справочника – штатное состояние, вегетация становится протоколом.
    Проверяется содержимое того файла, который есть.
    """
    if not isinstance(payload, Mapping):
        raise ArtifactContractError(
            f"refbook {source} must be a YAML mapping, got {type(payload).__name__}"
        )
    data = dict(payload)
    return _validate(Refbook, data, "refbook", REFBOOK_STRUCTURE, source)


def validate_knowledge_sources(payload: Mapping[str, Any],
                                source: str = "<memory>") -> dict[str, Any]:
    """Структурная проверка реестра источников `refbook/sources.yaml`."""
    if not isinstance(payload, Mapping):
        raise ArtifactContractError(
            f"knowledge sources {source} must be a YAML mapping, "
            f"got {type(payload).__name__}"
        )
    return _validate(KnowledgeSourceRegistry, dict(payload), "knowledge sources",
                     KNOWLEDGE_SOURCE_SCHEMA, source)


def validate_knowledge_review(payload: Mapping[str, Any],
                               source: str = "<memory>") -> dict[str, Any]:
    """Структурная проверка манифеста проверок `refbook/review/<slug>.yaml`."""
    if not isinstance(payload, Mapping):
        raise ArtifactContractError(
            f"knowledge review {source} must be a YAML mapping, "
            f"got {type(payload).__name__}"
        )
    return _validate(KnowledgeReviewManifest, dict(payload), "knowledge review",
                     KNOWLEDGE_REVIEW_SCHEMA, source)


def validate_cultivars(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    """Структурная проверка таблицы сортов.

    Вызывается из `cultivars.load_cultivars()` сразу после разбора YAML.
    Отсутствие файла проверкой не считается: культура без таблицы – штатное
    состояние, группа спелости тогда не определяется.
    """
    if not isinstance(payload, Mapping):
        raise ArtifactContractError(
            f"cultivars {source} must be a YAML mapping, got {type(payload).__name__}"
        )
    data = dict(payload)
    return _validate(CultivarsTable, data, "cultivars", CULTIVARS_STRUCTURE, source)


def validate_subjects(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    """Структурная проверка таблицы субъектов.

    Номера принимаются 1–13, как их пишет сайт. Схлопывание 13 в 12 –
    не здесь, а при сопоставлении.
    """
    if not isinstance(payload, Mapping):
        raise ArtifactContractError(
            f"subjects {source} must be a YAML mapping, got {type(payload).__name__}"
        )
    data = dict(payload)
    return _validate(SubjectsTable, data, "subjects", SUBJECTS_STRUCTURE, source)


def validate_score(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "score", SCORE_SCHEMA, source, allow_missing_legacy=True)
    applicability = data.get("applicability")
    timing_schema = (
        applicability.get("timing_schema") if isinstance(applicability, dict) else None
    )
    if timing_schema is not None and timing_schema not in SUPPORTED_SURVEY_TIMING_SCHEMAS:
        raise UnsupportedArtifactVersion(
            f"unsupported survey timing schema in {source}: {timing_schema!r}; "
            f"supported: {SUPPORTED_SURVEY_TIMING_SCHEMAS!r}"
        )
    return _validate(ScoreV1, data, "score", SCORE_SCHEMA, source)


def load_score(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "score")
    return validate_score(payload, source)


def validate_reasoning(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "reasoning", REASONING_SCHEMA, source)
    return _validate(ReasoningV2, data, "reasoning", REASONING_SCHEMA, source)


def load_reasoning(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "reasoning")
    return validate_reasoning(payload, source)


def validate_outbound(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "outbound", OUTBOUND_SCHEMA, source)
    weather = data.get("weather")
    if isinstance(weather, dict) and weather.get("schema") != WEATHER_SCHEMA:
        raise UnsupportedArtifactVersion(
            f"unsupported outbound weather schema in {source}: {weather.get('schema')!r}; "
            f"supported: {WEATHER_SCHEMA!r}"
        )
    cropcalc = data.get("cropcalc")
    if isinstance(cropcalc, dict):
        validate_cropcalc(cropcalc, f"{source}.cropcalc")
    return _validate(OutboundV1, data, "outbound", OUTBOUND_SCHEMA, source)


def load_outbound(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "outbound")
    return validate_outbound(payload, source)


def validate_outcome(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = _with_version(payload, "outcome", OUTCOME_SCHEMA, source, allow_missing_legacy=True)
    return _validate(Outcome, data, "outcome", OUTCOME_SCHEMA, source)


def load_outcome(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "outcome")
    return validate_outcome(payload, source)


def validate_case(payload: Mapping[str, Any], source: str = "<memory>") -> dict[str, Any]:
    data = dict(payload)
    meta = data.get("meta")
    actual = meta.get("version") if isinstance(meta, dict) else None
    if actual != CASE_SCHEMA:
        raise UnsupportedArtifactVersion(
            f"unsupported case schema in {source}: {actual!r}; supported meta.version: {CASE_SCHEMA!r}"
        )
    return _validate(Case, data, "case", CASE_SCHEMA, source)


def load_case(path: str | Path) -> dict[str, Any]:
    payload, source = _read_json_object(path, "case")
    return validate_case(payload, source)
