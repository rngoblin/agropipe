#!/usr/bin/env python3
"""Типизированный контракт канонической даты обследования.

Само разрешение источников остаётся только в geo.resolve_date(). Этот модуль
не выбирает дату, а валидирует и передаёт его результат downstream-коду.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Mapping, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


# v1.1 (18.09.2026, решение владельца): дата из анкеты на A минуя модель –
# источник intake. Документы v1.0 (исторические кейсы) читаются как были.
#
# Ответ на шаг даты в боте, перенос даты моделью и признак расхождения – не
# часть общего контракта, а поля только geo.json (GeoSurveyTimingV1 ниже):
# score.json уходит на B вторым проходом, а эти поля – только на A
# (TAILS.md, запись 18).
SURVEY_TIMING_SCHEMA_V1_0 = "agro.survey_timing/v1.0"
SURVEY_TIMING_SCHEMA = "agro.survey_timing/v1.1"
SUPPORTED_SURVEY_TIMING_SCHEMAS = (SURVEY_TIMING_SCHEMA_V1_0, SURVEY_TIMING_SCHEMA)
A_ONLY_TIMING_FIELDS = ("date_survey_answer", "date_survey_model", "date_model_mismatch")
TIMING_FIELDS = (
    "timing_schema",
    "date_survey",
    "date_survey_source",
    "date_survey_claimed",
    "date_mismatch",
    "date_spread_days",
)


class SurveyTimingV1(BaseModel):
    """Форма timing-полей geo.json и score.applicability.

    `date_survey` сохраняет историческое имя wire-поля, но по контракту это
    только resolved date. Claimed date имеет отдельное поле и не используется
    как альтернативный downstream input после появления geo.json.

    Claimed – заявленная дата: из анкеты (`intake`), а без неё – перенесённая
    моделью из текста (`text`).
    """

    model_config = ConfigDict(extra="forbid")

    timing_schema: Literal["agro.survey_timing/v1.0", "agro.survey_timing/v1.1"] = SURVEY_TIMING_SCHEMA
    date_survey: date | None = None
    date_survey_source: Literal["exif", "intake", "text"] | None = None
    date_survey_claimed: date | None = None
    date_mismatch: bool = False
    date_spread_days: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_semantics(self):
        resolved = self.date_survey
        claimed = self.date_survey_claimed

        if self.timing_schema == SURVEY_TIMING_SCHEMA_V1_0 and self.date_survey_source == "intake":
            raise ValueError("survey timing v1.0 cannot carry intake source")

        if resolved is None:
            if self.date_survey_source is not None or claimed is not None or self.date_mismatch:
                raise ValueError("unresolved survey date cannot have source, claimed value or mismatch")
            return self

        if self.date_survey_source is None:
            raise ValueError("resolved survey date requires date_survey_source")
        if self.date_survey_source in ("text", "intake") and claimed is not None and resolved != claimed:
            raise ValueError("stated survey date must equal claimed survey date")
        if self.date_mismatch:
            if self.date_survey_source != "exif" or claimed is None:
                raise ValueError("date mismatch requires EXIF-resolved and claimed survey dates")
            if abs((resolved - claimed).days) <= 1:
                raise ValueError("date mismatch is significant only when dates differ by more than one day")
        elif self.date_survey_source == "exif" and claimed is not None:
            if abs((resolved - claimed).days) > 1:
                raise ValueError("claimed and EXIF dates differ by more than one day without mismatch flag")
        return self

    @property
    def resolved_iso(self) -> str | None:
        return self.date_survey.isoformat() if self.date_survey else None

    @property
    def claimed_iso(self) -> str | None:
        return self.date_survey_claimed.isoformat() if self.date_survey_claimed else None

    def as_json_dict(self) -> dict:
        return self.model_dump(mode="json")


class GeoSurveyTimingV1(SurveyTimingV1):
    """Timing geo.json: общий контракт плюс поля только стороны A.

    `date_survey_answer` – ответ на шаг даты в боте (given / unknown /
    not_asked: «не знаю» и «не спросили» различаются). `date_survey_model` –
    что перенесла модель, всегда, для сверки с анкетой; расхождение –
    `date_model_mismatch`. В score.json не копируются: survey_timing_from_mapping
    берёт только TIMING_FIELDS.
    """

    date_survey_answer: Literal["given", "unknown", "not_asked"] = "not_asked"
    date_survey_model: date | None = None
    date_model_mismatch: bool = False

    @model_validator(mode="after")
    def validate_a_only_fields(self):
        claimed = self.date_survey_claimed
        model = self.date_survey_model
        if self.timing_schema == SURVEY_TIMING_SCHEMA_V1_0 and (
            self.date_survey_answer != "not_asked" or model is not None or self.date_model_mismatch
        ):
            raise ValueError("survey timing v1.0 cannot carry v1.1 fields")
        if self.date_survey_source == "intake" and self.date_survey_answer != "given":
            raise ValueError("intake-resolved survey date requires answer 'given'")
        if model is not None and claimed is not None and model != claimed:
            if not self.date_model_mismatch:
                raise ValueError("model-transferred date differs from claimed date without flag")
        elif self.date_model_mismatch:
            raise ValueError("model mismatch requires a model date different from the claimed date")
        if self.date_survey is None and model is not None:
            raise ValueError("unresolved survey date cannot have a model-transferred date")
        return self

    def as_json_dict(self) -> dict:
        if self.timing_schema == SURVEY_TIMING_SCHEMA_V1_0:
            return self.model_dump(mode="json", exclude=set(A_ONLY_TIMING_FIELDS))
        return self.model_dump(mode="json")


def survey_timing_from_mapping(data: Mapping[str, Any] | None) -> SurveyTimingV1:
    """Валидирует timing-поля составного geo/applicability документа."""
    source = data or {}
    payload = {field: source[field] for field in TIMING_FIELDS if field in source}
    return SurveyTimingV1.model_validate(payload)


def parse_intake_survey_date(value: str | None) -> date | None:
    """Строка «съёмка» intake.md: бот пишет ДД.ММ.ГГГГ; ISO тоже принимается.
    Заглушка («не заявлена») и свободный текст – None, дата не выдумывается."""
    if not value:
        return None
    text = value.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None
