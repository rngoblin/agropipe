#!/usr/bin/env python3
"""Кейс через настоящую сборку приёма – для тестов и скриптов приёмки.

AUDIT.md, К3, задача Б: граница пропускает наружу только кадры, которые
приём сам учёл (assembly.json, media_provenance.json, неизменяемые
исходники, копия манифеста в .state/case-assembly/). Синтетический кейс,
сложенный руками в photos/, граница отвергает – поэтому тесты и скрипты
приёмки строят кейс этим помощником.

Что делается по-настоящему: intake.assemble_case собирает кейс из черновика
тем же кодом, что после кнопки «Материалы загружены» (исходники, пересжатие,
учёт медиа, листки в paper_sheet/, manifest media_slots, копия в .state).
Что подготовлено помощником: сам черновик. Имена кадров задаются вызывающим
(бот назвал бы их 001.jpg, 002.jpg), имя кейса – тоже (бот выдал бы
<дата>_NNN). intake.md и прочие файлы кейса пишутся поверх собранного, как
раньше их писали тесты.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping, Sequence

import intake
import media_retention
from state_atomicity import atomic_write_bytes, sha256_file

DEFAULT_USER_ID = "900000001"


def solid_jpeg(size: tuple[int, int], color: tuple[int, int, int]) -> bytes:
    """Однотонный JPEG – синтетический кадр для тестов и приёмки."""
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", size, color=color).save(buffer, "JPEG")
    return buffer.getvalue()


@contextmanager
def _intake_rooted(cases_root: Path, case_id: str) -> Iterator[None]:
    saved_cases_dir, saved_next_case_id = intake.CASES_DIR, intake.next_case_id
    intake.CASES_DIR = cases_root
    intake.next_case_id = lambda: case_id
    try:
        yield
    finally:
        intake.CASES_DIR, intake.next_case_id = saved_cases_dir, saved_next_case_id


def build_intake_case(
    cases_root: Path | str,
    case_id: str,
    *,
    photos: Sequence[tuple[str, bytes]] = (),
    paper_sheets: Sequence[tuple[str, bytes]] = (),
    files: Mapping[str, str | bytes] | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> Path:
    """Собрать cases_root/<case_id> настоящим intake.assemble_case.

    photos – кадры разбора (имя, байты) в photos/ черновика;
    paper_sheets – листки (слот paper) в paper_sheet/ черновика;
    files – файлы кейса поверх сборки (intake.md, voice.txt, extraction.json…).
    Копия манифеста ложится в cases_root.parent/.state/case-assembly/.
    """
    cases_root = Path(cases_root)
    cases_root.mkdir(parents=True, exist_ok=True)
    with _intake_rooted(cases_root, case_id):
        intake.ensure_intake_session(user_id)
        draft = intake.draft_dir(user_id)
        for directory, rows in (("photos", photos), (intake.PAPER_SHEET_DIR, paper_sheets)):
            for name, content in rows:
                if directory == "photos":
                    media_retention.preserve_original(draft, content, "photo")
                target = draft / directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, content, expected_sha256=None)
        meta = intake.load_meta(user_id)
        meta.update({"photos": len(photos), "paper_sheets": len(paper_sheets)})
        intake.save_meta(user_id, meta)
        case_id_assembled, _ = asyncio.run(intake.assemble_case(user_id, meta))
    case_dir = cases_root / case_id_assembled
    for relative, content in (files or {}).items():
        target = case_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        # поверх собранного (intake.md уже написан сборкой) – с хешем текущего
        expected = sha256_file(target) if target.is_file() else None
        atomic_write_bytes(target, data, expected_sha256=expected)
    return case_dir
