#!/usr/bin/env python3
"""Загрузка словаря шаблонных строк языка. Общий для build_case.py
и template/render.py – не дублировать локально в каждом.
"""
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent


def load_lang(lang: str) -> dict:
    path = HERE / f"{lang}.yaml"
    if not path.is_file():
        raise SystemExit(f"нет словаря языка: {path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))
