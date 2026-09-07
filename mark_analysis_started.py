#!/usr/bin/env python3
"""Метка "разбор кейса начался" – между сборкой материала (кейс "собран")
и появлением PDF ("готов") проходит около часа ручного разбора (шаги 3-7
РУНБУКА), и до этой метки это никак не отражалось в файлах: панель кейсов
не могла отличить "разбирают прямо сейчас" от "собрали и забыли три дня
назад".

    .venv/bin/python mark_analysis_started.py cases/<id>

Первая команда шага 3 РУНБУКА ("Извлечение") – до `/clear` и до промпта
EXTRACTION, чтобы метка стояла раньше первого обращения модели к кадрам,
а не после него.

Идемпотентна: если `ANALYSIS_STARTED` уже стоит, время не перезаписывается –
панели важно, когда разбор НАЧАЛСЯ, а не когда эта команда запускалась
последний раз (перезапуск шага после обрыва не должен обнулять «висит
с такого-то часа»).

Снимается не отсюда, а `template/render.py` (`_clear_analysis_started`) –
сразу после того, как дописан `<...>_zakluchenie.pdf` (шаг 7). Руками
метку не снимать: если PDF уже есть, а метка всё ещё стоит – это сама
по себе находка (render.py упал уже после записи файла, или кейс
пересобирали мимо шага 7), не ошибка панели.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

from state_atomicity import AtomicWriteConflict, atomic_write_json

MARKER_FILENAME = "ANALYSIS_STARTED"


def mark(case_dir: Path) -> bool:
    """True, если метку поставили сейчас; False – уже стояла (идемпотентность)."""
    path = case_dir / MARKER_FILENAME
    try:
        atomic_write_json(
            path,
            {"started_at": datetime.now().isoformat(timespec="seconds")},
            expected_sha256=None,
        )
        return True
    except AtomicWriteConflict:
        return False


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("использование: mark_analysis_started.py cases/<id>")
        raise SystemExit(2)
    case_dir = Path(sys.argv[1])
    if not case_dir.is_dir():
        print(f"! {case_dir} не найдена")
        raise SystemExit(1)
    marker = case_dir / MARKER_FILENAME
    if mark(case_dir):
        print(f"OK: {marker} создан")
    else:
        data = json.loads(marker.read_text(encoding="utf-8"))
        print(f"OK: {marker} уже стоит с {data['started_at']}, не трогаю")
