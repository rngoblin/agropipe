#!/usr/bin/env python3
"""Hypothesis ordering and rank separation; weights never confirm a cause.

Existing 50 / 15 thresholds only describe whether a leading hypothesis is
separable. Client diagnostic status lives in diagnostic_presentation.py.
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
    """Весов недостаточно для выделения ведущей гипотезы."""
    real, undetermined = split_rows(rows)
    if not real:
        return True
    lead = real[0]["p"]
    return lead < LEAD_MIN_P or sum(row["p"] for row in undetermined) >= lead


def lead_is_distinct(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Ведущую версию можно выделить как основную."""
    if lead_is_weak(rows):
        return False
    gap = real_gap(rows)
    return gap is None or gap >= GAP_MIN_PP


def lead_established(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Legacy API: weights alone cannot establish a diagnosis.

    Use lead_is_distinct for ranking, diagnostic_status for client presentation.
    """
    return False
