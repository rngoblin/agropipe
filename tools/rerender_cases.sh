#!/usr/bin/env bash
# Пересобирает заключения во всех cases/*/case.json текущим шаблоном
# (template/render.py, TEMPLATE_VERSION из окружения или по умолчанию v2) –
# не через build_case.py: reasoning.json/score.json не трогаются, дата
# meta.generated_at не переезжает на сегодня, слаг файла не меняется.
#
# Перед перерендером старые *_zakluchenie.{pdf,html} и *_list.{pdf,html}
# каждого кейса уводятся в cases/<id>/<архив>/ – на диске никогда не
# остаётся смесь старого и нового вывода. Тот же приём, что был при
# переносе на v2 (cases/*/_pre_v2/, TASK_v3_1_close_executor_deploy.md,
# блок D5).
#
#   tools/rerender_cases.sh [имя_архива]
#
# имя_архива по умолчанию _pre_v3_2 (BRIEF_v3_2_clean_service_text.md) –
# при следующей смене шаблона передать своё, чтобы не смешивать поколения
# архивов в одной папке.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

ARCHIVE_NAME="${1:-_pre_v3_2}"
PYTHON="$HERE/.venv/bin/python"

shopt -s nullglob

count=0
for case_json in cases/*/case.json; do
  case_dir="$(dirname "$case_json")"
  case_id="$(basename "$case_dir")"

  old_outputs=("$case_dir"/*_zakluchenie.pdf "$case_dir"/*_zakluchenie.html \
               "$case_dir"/*_list.pdf "$case_dir"/*_list.html)
  if [ "${#old_outputs[@]}" -gt 0 ]; then
    mkdir -p "$case_dir/$ARCHIVE_NAME"
    mv "${old_outputs[@]}" "$case_dir/$ARCHIVE_NAME/"
    echo "$case_id: старый вывод -> $ARCHIVE_NAME/"
  fi

  echo "$case_id: рендер..."
  "$PYTHON" template/render.py "$case_json"
  count=$((count + 1))
done

echo "---"
echo "готово: $count кейс(ов) с case.json перерендерено"
