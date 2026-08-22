#!/usr/bin/env bash
# Первичная настройка. Запускать из корня AUTOMATIZATION:  bash setup.sh
set -e

echo "==> Виртуальное окружение (.venv)"
PYBIN=""
for cand in python3.12 python3.13 python3.11 python3.10; do
  if command -v "$cand" >/dev/null 2>&1; then
    PYBIN="$cand"
    break
  fi
done
if [ -z "$PYBIN" ]; then
  echo "Нужен Python 3.10 или новее в PATH (python3.10..python3.13)." >&2
  echo "Системный /usr/bin/python3 (3.9) для рендера не годится: он не видит" >&2
  echo "библиотеки Homebrew, WeasyPrint падает на импорте. Поставьте:" >&2
  echo "    brew install python@3.12" >&2
  exit 1
fi
echo "    интерпретатор: $PYBIN ($(command -v "$PYBIN"))"
"$PYBIN" -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet weasyprint jinja2

echo "==> Шрифты IBM Plex"
mkdir -p template/fonts
TMP=$(mktemp -d)
cd "$TMP"
npm pack @ibm/plex-sans @ibm/plex-mono >/dev/null 2>&1
for f in *.tgz; do tar xzf "$f"; mv package "${f%.tgz}"; done
cd - >/dev/null

SANS=$(find "$TMP" -path "*plex-sans*/fonts/complete/woff" -type d | head -1)
MONO=$(find "$TMP" -path "*plex-mono*/fonts/complete/woff" -type d | head -1)
for w in Regular Medium SemiBold Bold Italic; do
  cp "$SANS/IBMPlexSans-$w.woff" template/fonts/
done
for w in Regular Medium SemiBold; do
  cp "$MONO/IBMPlexMono-$w.woff" template/fonts/
done
rm -rf "$TMP"
ls template/fonts/

echo "==> Структура"
mkdir -p cases refbook

echo "==> Проверка рендера"
.venv/bin/python template/render.py template/case_sample.json cases/_smoke.pdf

echo "==> Готово"
