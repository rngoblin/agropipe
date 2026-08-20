#!/usr/bin/env bash
# Первичная настройка. Запускать из корня AUTOMATIZATION:  bash setup.sh
set -e

echo "==> Python-зависимости"
python3 -m pip install --user weasyprint jinja2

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
cd template && python3 render.py case_sample.json ../cases/_smoke.pdf && cd ..

echo "==> Готово"
