#!/usr/bin/env python3
"""Ряд диагностических версий: правило 4 CLAUDE.md в одном месте.

- «не определено» – всегда последняя строка ряда, при любом весе;
- сортировка по убыванию – только среди настоящих версий;
- ведущая версия и разрыв V1/V2 считаются без строки «не определено»;
- ведущая ниже 50 % или вес «не определено» не меньше веса ведущей –
  диагноз не установлен;
- разрыв V1/V2 меньше 15 п.п. – основная версия не выделяется.

Пользуются: reasoning/CHECK_REASONING.py (проверка JSON второго прохода),
llm_execution/normalization.py (канонический порядок ответа модели),
template/render.py (лист решения и полное заключение), build_case.py
(фраза футера «вид определён»). AUDIT.md, В2.

Проверки template/CHECK_lead_version.py и tests/test_undetermined_row.py
держат порог у себя намеренно: ожидание не должно ломаться вместе с кодом.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

UNDETERMINED_PREFIX = "не определ"
LEAD_MIN_P = 50
GAP_MIN_PP = 15


def is_undetermined(row: Mapping[str, Any]) -> bool:
    return str(row.get("name", "")).strip().lower().startswith(UNDETERMINED_PREFIX)


def split_rows(rows: Sequence[Mapping[str, Any]]) -> tuple[list, list]:
    """(настоящие версии, строки «не определено») в исходном порядке."""
    real = [row for row in rows if not is_undetermined(row)]
    undetermined = [row for row in rows if is_undetermined(row)]
    return real, undetermined


def canonical_order(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """Индексы строк в каноническом порядке: настоящие версии по убыванию p
    (при равенстве – порядок провайдера, сортировка устойчивая), затем
    «не определено» в исходном порядке."""
    real = [i for i, row in enumerate(rows) if not is_undetermined(row)]
    undetermined = [i for i, row in enumerate(rows) if is_undetermined(row)]
    return sorted(real, key=lambda i: -rows[i]["p"]) + undetermined


def real_gap(rows: Sequence[Mapping[str, Any]]) -> int | None:
    """Разрыв V1/V2 среди настоящих версий; None, если настоящих меньше двух."""
    real, _ = split_rows(rows)
    if len(real) < 2:
        return None
    return real[0]["p"] - real[1]["p"]


def lead_is_weak(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Диагноз не установлен независимо от разрыва."""
    real, undetermined = split_rows(rows)
    if not real:
        return True
    lead = real[0]["p"]
    return lead < LEAD_MIN_P or sum(row["p"] for row in undetermined) >= lead


def lead_established(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Ведущую версию можно выделить как основную."""
    if lead_is_weak(rows):
        return False
    gap = real_gap(rows)
    return gap is None or gap >= GAP_MIN_PP
