#!/usr/bin/env python3
"""Проверка фикстур по контракту (RECON.md §4) — не Pydantic-схема, в проекте
её нет (TASK_v3_1_close_executor_deploy.md, блок C: заменено сверкой ключей
со скриптом взамен валидации схемой). Ключи верхнего уровня необязательны
(шаблон читает их через {% if %}, Jinja по умолчанию не падает на
отсутствующем ключе – проверено эмпирически: test_01.json не несёт
confidence_ladder/checked_absent/not_checked/harvest_readiness/
yield_potential/vegetation/quality_protocol вовсе и рендерится штатно),
поэтому падаем только на НЕИЗВЕСТНОМ ключе верхнего уровня (не из эталона
buguruslan_corn.json) – опечатка или расширение контракта мимо документа.
harvest_readiness/yield_potential/vegetation вправе нести свои
документированные подполя при заполнении (см. ALLOWED_SUBKEYS).

    python experiments/visual-v2/CHECK_fixtures.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REFERENCE = HERE / "fixtures" / "buguruslan_corn.json"

ALLOWED_SUBKEYS = {
    "harvest_readiness": {"target", "ready", "window", "basis"},
    "yield_potential": {"status", "range", "note"},
    "vegetation": {"status", "gdd", "maturity_group", "days_to_maturity_range",
                   "temperature_limit_date", "harvest_window", "limited",
                   "assumptions", "note"},
}


def check(fixture: dict, reference: dict, label: str) -> list[str]:
    bad = []
    extra = set(fixture) - set(reference)
    for key in sorted(extra):
        bad.append(f"{label}: неизвестный ключ верхнего уровня {key!r} (нет в эталоне)")
    for branch, allowed in ALLOWED_SUBKEYS.items():
        unknown = set(fixture.get(branch) or {}) - allowed
        if unknown:
            bad.append(f"{label}: {branch} несёт недокументированные подполя {sorted(unknown)}")
    return bad


if __name__ == "__main__":
    reference_data = json.loads(REFERENCE.read_text(encoding="utf-8"))
    all_bad: list[str] = []
    for path in sorted(HERE.joinpath("fixtures").glob("*.json")):
        if path == REFERENCE:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        all_bad += check(data, reference_data, path.stem)
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
