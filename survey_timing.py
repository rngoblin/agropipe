#!/usr/bin/env python3
"""Типизированный контракт канонической даты обследования.

Само разрешение источников остаётся только в geo.resolve_date(). Этот модуль
не выбирает дату, а валидирует и передаёт его результат downstream-коду.
"""
from __future__ import annotations

from datetime import date
from typing import Literal, Mapping, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


SURVEY_TIMING_SCHEMA = "agro.survey_timing/v1.0"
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
    """

    model_config = ConfigDict(extra="forbid")

    timing_schema: Literal["agro.survey_timing/v1.0"] = SURVEY_TIMING_SCHEMA
    date_survey: date | None = None
    date_survey_source: Literal["exif", "text"] | None = None
    date_survey_claimed: date | None = None
    date_mismatch: bool = False
    date_spread_days: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_semantics(self):
        resolved = self.date_survey
        claimed = self.date_survey_claimed

        if resolved is None:
            if self.date_survey_source is not None or claimed is not None or self.date_mismatch:
                raise ValueError("unresolved survey date cannot have source, claimed value or mismatch")
            return self

        if self.date_survey_source is None:
            raise ValueError("resolved survey date requires date_survey_source")
        if self.date_survey_source == "text" and claimed is not None and resolved != claimed:
            raise ValueError("text-resolved survey date must equal claimed survey date")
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


def survey_timing_from_mapping(data: Mapping[str, Any] | None) -> SurveyTimingV1:
    """Валидирует timing-поля составного geo/applicability документа."""
    source = data or {}
    payload = {field: source[field] for field in TIMING_FIELDS if field in source}
    return SurveyTimingV1.model_validate(payload)
