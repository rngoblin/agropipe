#!/usr/bin/env python3
"""Проверка фикстур по формальной схеме (template/case_schema.py).

TASK_polish_queue.md, блок C4: решение TASK_v3_1 (блок C) заменить
Pydantic-валидацию сверкой ключей с эталонным `buguruslan_corn.json`
отменено осознанно – сверка ключей ловила только неизвестные ключи
верхнего уровня, не форму и типы вложенных полей (расхождение внутри
`harvest_readiness`/`yield_potential`/`vegetation`/`objects[].versions[]`
проходило бы молча). Схема – та же, что валидирует `case.json` на выходе
`build_case.py` и на входе `template/render.py`: одна форма истины, не
три отдельных представления контракта.

    python experiments/visual-v2/CHECK_fixtures.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent

sys.path.insert(0, str(REPO_ROOT))
from template.case_schema import Case  # noqa: E402
from pydantic import ValidationError  # noqa: E402


def check(data: dict, label: str) -> list[str]:
    try:
        Case.model_validate(data)
    except ValidationError as e:
        return [f"{label}: {' -> '.join(str(x) for x in err['loc'])}: {err['msg']}"
                for err in e.errors()]
    return []


if __name__ == "__main__":
    all_bad: list[str] = []
    for path in sorted(HERE.joinpath("fixtures").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        all_bad += check(data, path.stem)
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
