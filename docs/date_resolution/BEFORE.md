# Survey date до P0.2

Дата фиксации: 2026-09-06.

## Фактический data flow

1. `intake.py::_render_intake_md()` записывает заявленную человеком дату в строку `съёмка` файла `intake.md`.
2. Первый проход формирует `extraction.timing.date_survey.value`. Это claimed date из текста обращения, а не дата, извлечённая из фотографии. Формат проверяет `extraction/CHECK_EXTRACTION.py`.
3. `exif_extract.read_one()` читает `DateTimeOriginal`, а `exif_extract.summarize()` выбирает самую позднюю дату среди кадров и сохраняет её как `photo_exif.json.date_survey`. Разброс дат кадров сохраняется отдельно в `date_spread_days`.
4. `geo.resolve_date()` читает claimed date из `extraction.json` и EXIF date из `photo_exif.json`. Правило разрешения уже задано: EXIF имеет приоритет, при отсутствии EXIF используется claimed, при отсутствии обеих дат resolved date остаётся пустой.
5. `geo.py` объединяет координаты с результатом `resolve_date()` и выводит `geo.json`. Поле `geo.json.date_survey` фактически является resolved date, но этот контракт не типизирован и не версионирован.
6. `weather._auto_params()` использует `geo.json.date_survey` как конец погодного диапазона.
7. `reasoning/SCORE.py::_resolved_lag_days()` использует `geo.json.date_survey` для лага и применимости, затем переносит date provenance в `score.json.applicability`.
8. `build_case.build()` использует `score.json.applicability.date_survey` для `case.json.meta.date_survey`; шаблон показывает эту дату и её источник. При mismatch заявленная дата остаётся в `verdict.applicability.date_survey_claimed` и в пояснении документа.
9. `CROPCALC.calc_vegetation()` получает `geo.json`, но для `harvest_window_note()` напрямую читает `extraction.timing.date_survey.value`. Поэтому vegetation/harvest logic может использовать claimed date при том, что weather, SCORE и report используют resolved date.

## Precedence и mismatch

- EXIF date берётся из самой поздней даты среди кадров.
- EXIF date при наличии становится resolved date.
- Без EXIF resolved date равна claimed date.
- Mismatch считается значимым, если абсолютная разница между claimed и EXIF больше суток.
- `date_spread_days` означает разброс дат между EXIF кадров, а не величину claimed/EXIF mismatch.
- До P0.2 `date_survey_claimed` сохраняется только при значимом mismatch. При совпадении дат и при fallback без EXIF claimed provenance теряется из `geo.json`.

## Consumers до исправления

| Consumer | Фактический источник survey date | Состояние |
|---|---|---|
| `weather.py::_auto_params()` | `geo.json.date_survey` | resolved |
| `reasoning/SCORE.py::_resolved_lag_days()` | `geo.json.date_survey`, fallback на extraction lag | resolved в штатной цепочке |
| `build_case.py::build()` и report | `score.applicability.date_survey`, fallback на extraction | resolved в штатной цепочке |
| `CROPCALC.py::calc_vegetation()` | `extraction.timing.date_survey.value` | claimed, defect |
| `dashboard.data.case_summary()` | строка `съёмка` из `intake.md` | claimed, операционное отображение исходного ввода |
| `outbound.build_package()` | строка `съёмка` из `intake.md` | claimed, не участвует в расчётах P0.2 |

## Доказанный эффект

При claimed `2026-08-10` и EXIF `2026-08-14` weather заканчивает ряд на `2026-08-14`, SCORE считает lag от `2026-08-14`, итоговый report показывает `2026-08-14`, но `CROPCALC.harvest_window_note()` считает остаток суток до температурного ограничения от `2026-08-10`. Один документ получает две разные календарные основы.
