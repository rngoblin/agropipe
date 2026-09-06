#!/usr/bin/env python3
"""Форма и чтение обратной связи по результату (TASK_outcome_and_health.md,
блок A) – cases/<id>/outcome.json. Ничего про MAX, про кнопки, про webhook:
это отдельно в intake.py (handle_outcome_callback/handle_outcome_text_reply),
намеренно, чтобы dashboard/ мог читать outcome.json для показа в панели, не
затягивая через импорт весь intake.py с его асинхронным клиентом MAX
(тот же принцип, что и в dashboard/config.py про "не импортирует intake.py
целиком").

Схема – template/case_schema.py.Outcome, как и case.json.
"""
from __future__ import annotations

import json
from pathlib import Path

from artifact_contracts import (
    ArtifactContractError,
    OUTCOME_SCHEMA,
    load_outcome as load_outcome_contract,
)

VERDICT_LABELS = {
    "confirmed": "ведущая версия верна",
    "different": "оказалось другое",
    "partial": "частично",
    "unknown": "пока неизвестно",
}
VERDICT_ORDER = ["confirmed", "different", "partial", "unknown"]

METHOD_LABELS = {
    "field": "осмотр в поле",
    "dissection": "вскрытие, разрез",
    "lab": "лаборатория",
    "agronomist": "мнение агронома",
    "other": "иначе",
}
METHOD_ORDER = ["field", "dissection", "lab", "agronomist", "other"]

# Шаг 2 (свободный текст "что именно оказалось") спрашивается только для
# этих вердиктов (A2, п.2) – "ведущая версия верна"/"пока неизвестно" не
# нуждаются в уточнении.
DETAIL_VERDICTS = {"different", "partial"}

BUTTON_TEXT = "Сообщить результат"


def outcome_path(case_dir: Path) -> Path:
    return case_dir / "outcome.json"


def load_outcome(case_dir: Path) -> dict | None:
    p = outcome_path(case_dir)
    if not p.is_file():
        return None
    try:
        return load_outcome_contract(p)
    except ArtifactContractError:
        return None


def leading_version_snapshot(case_dir: Path) -> tuple[str | None, int | None]:
    """Ведущая версия первого объекта case.json и её процент – читается в
    момент вызова, не кешируется: вызывающая сторона решает, когда именно
    "сейчас" – при ответе на опрос (см. intake.finalize_outcome), не когда
    панель позже отрисовывает карточку (заключение может быть перевыпущено,
    старый ответ не должен внезапно унаследовать новую версию)."""
    case_path = case_dir / "case.json"
    if not case_path.is_file():
        return None, None
    try:
        case = json.loads(case_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None, None
    objects = case.get("objects") or []
    if not objects:
        return None, None
    versions = objects[0].get("versions") or []
    if not versions:
        return None, None
    top = max(versions, key=lambda v: v.get("p") or 0)
    return top.get("name"), top.get("p")


def describe(outcome: dict) -> str:
    """Короткое читаемое резюме уже записанного ответа – используется и
    ботом (предложение заменить), и панелью (карточка кейса)."""
    verdict = VERDICT_LABELS.get(outcome.get("verdict"), outcome.get("verdict") or "—")
    parts = [f"вердикт: {verdict}"]
    if outcome.get("actual_diagnosis"):
        parts.append(f"оказалось: {outcome['actual_diagnosis']}")
    method = outcome.get("verification_method")
    if method:
        parts.append(f"проверка: {METHOD_LABELS.get(method, method)}")
    return "; ".join(parts)


# Код (не текст) – для CSS-класса значка в панели (dashboard/templates/
# cases.html.j2), текст выводится через STATUS_LABELS отдельно: "пока
# неизвестно" содержит пробел и не годится куском имени класса.
NO_ANSWER = "no_answer"

STATUS_LABELS = {
    "confirmed": "подтверждено",
    "different": "опровергнуто",
    "partial": "частично",
    "unknown": "пока неизвестно",
    NO_ANSWER: "нет ответа",
}


def status_code(outcome_dict: dict | None) -> str:
    """Код статуса для колонки в списке кейсов и для сводки (A4) – только
    для уже отправленных кейсов, вызывающая сторона решает, звать ли вообще
    (для неотправленных ответа не может быть в принципе, это не "нет
    ответа", а "не применимо")."""
    if outcome_dict is None:
        return NO_ANSWER
    return outcome_dict.get("verdict") or NO_ANSWER
