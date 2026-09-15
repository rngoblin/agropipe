"""Модель провайдера задаётся конфигом, а не строкой в коде."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
RUNTIME_PACKAGES = ("server_boundary", "llm_execution", "evals", "dashboard")
RUNTIME_MODULES = ("owner_test_e2e.py", "owner_workflow.py", "bot.py", "intake.py")
MODEL_ID = re.compile(r"(?<![A-Za-z0-9])(?:chatgpt|gpt|claude|o[1-9])-[0-9a-z]", re.IGNORECASE)


def _runtime_files() -> list[Path]:
    files = [ROOT / name for name in RUNTIME_MODULES]
    for package in RUNTIME_PACKAGES:
        files.extend(
            path for path in sorted((ROOT / package).rglob("*.py"))
            if "__pycache__" not in path.parts
        )
    return files


@pytest.mark.fast
def test_runtime_code_has_no_provider_model_literals():
    found = []
    for path in _runtime_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and MODEL_ID.search(node.value)
            ):
                found.append(f"{path.relative_to(ROOT)}:{node.lineno}: {node.value!r}")
    assert found == []
