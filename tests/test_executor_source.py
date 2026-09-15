"""Исполнитель берётся только из i18n executor_name (AUDIT.md, В6 и В8).

Каждый тест подменяет executor_name во временной копии каталога i18n/:
реальный i18n/ru.yaml не меняется, загрузчик i18n.loader переводится на
копию через его HERE.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
EXECUTOR_LINE = 'executor_name: "ООО «ЕвроАгроКемикалс»"'


def _i18n_copy(tmp_path: Path, executor_name: str) -> Path:
    copy = tmp_path / "i18n"
    shutil.copytree(REPO_ROOT / "i18n", copy, ignore=shutil.ignore_patterns("__pycache__"))
    ru = copy / "ru.yaml"
    text = ru.read_text(encoding="utf-8")
    assert EXECUTOR_LINE in text, "эталонная строка executor_name в i18n/ru.yaml изменилась"
    ru.write_text(text.replace(EXECUTOR_LINE, f'executor_name: "{executor_name}"'), encoding="utf-8")
    return copy


@pytest.mark.fast
def test_bot_greeting_follows_i18n_executor_name(tmp_path, hermetic_env):
    copy = _i18n_copy(tmp_path, "ООО «Проверочный Исполнитель»")
    script = (
        "import pathlib, i18n.loader\n"
        f"i18n.loader.HERE = pathlib.Path({str(copy)!r})\n"
        "import bot\n"
        "print(bot.GREETING)\n"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT, env=hermetic_env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert "ООО «Проверочный Исполнитель»" in result.stdout, result.stdout
    assert "ЕвроАгроКемикалс" not in result.stdout, result.stdout


@pytest.mark.render
def test_executor_check_catches_second_entity_in_i18n(tmp_path, monkeypatch):
    import i18n.loader

    copy = _i18n_copy(tmp_path, "ООО «ЕвроАгроКемикалс» совместно с ООО «АгроЭксперт»")
    monkeypatch.setattr(i18n.loader, "HERE", copy)
    # check_zakluchenie() сам выставляет TEMPLATE_VERSION под каждую версию –
    # monkeypatch возвращает переменную окружения после теста
    monkeypatch.setenv("TEMPLATE_VERSION", os.environ.get("TEMPLATE_VERSION", "v2"))
    spec = importlib.util.spec_from_file_location(
        "_check_executor_under_test", REPO_ROOT / "template" / "CHECK_executor.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)

    out = tmp_path / "render"
    out.mkdir()
    problems = check.check_zakluchenie(out, versions=("v2",))
    assert any("АгроЭксперт" in item and "render() " in item and " v2:" in item for item in problems), problems
