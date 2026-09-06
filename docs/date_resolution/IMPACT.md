# Impact P0.2

Дата прогона: 2026-09-06. Все кейсы собраны в pytest temporary directories. Реальный `cases/` не использовался как источник или workspace.

## Каноническое правило

`extraction.timing.date_survey.value` сохраняется как claimed date → `geo.resolve_date()` применяет существующий EXIF-first precedence → `geo.json.date_survey` становится единственной resolved date → weather, SCORE, CROPCALC и final case/report читают resolved date через `SurveyTimingV1`.

Контракт: `agro.survey_timing/v1.0`. Поля сохраняют существующие имена `date_survey`, `date_survey_source`, `date_survey_claimed`, `date_mismatch`, `date_spread_days`. Величина claimed/EXIF mismatch отдельно не сохраняется: прежний код поддерживал только булев порог больше суток. `date_spread_days` по-прежнему означает разброс между EXIF датами кадров.

## Специальные date fixtures

| Fixture | Claimed | Resolved | Mismatch | Cropcalc | Vegetation/harvest before → after | SCORE | Final case/report | Ожидаемо |
|---|---|---|---|---|---|---|---|---|
| `exif_matches_claimed` | 2026-08-10 | 2026-08-10, EXIF | Нет | GDD 100,0; дни 14–16, без изменения | Окно от 10.08 → от 10.08, без изменения | lag 8 → 8 | 10.08 → 10.08; false mismatch-note | Да |
| `exif_mismatch_claimed` | 2026-08-10 | 2026-08-14, EXIF | Да | GDD 140,0 и дни 10–12 не изменились | От claimed: `limited=false`, остаток не считался критичным → от resolved: `limited=true`, остаток 6 суток | lag 4 → 4 | Дата 14.08 не изменилась; vegetation/report теперь показывают canonical окно; claimed 10.08 сохранена в mismatch provenance | Да, это исправляемый defect |
| `exif_missing_claimed` | 2026-08-10 | 2026-08-10, text | Нет | GDD 100,0; дни 14–16, без изменения | Окно от 10.08 → от 10.08, без изменения | lag 8 → 8 | 10.08 → 10.08; false mismatch-note | Да, fallback сохранён |
| `date_unavailable` | Нет | Нет | Нет | `vegetation.status=протокол`, без изменения | Не рассчитывалось → не рассчитывается | lag `null` → `null`, level `не определена` | Дата отсутствует, новая fallback semantics не добавлена | Да |

Mismatch fixture также подтверждает согласованность: `weather.end_date=2026-08-14`, `score.applicability.date_survey=2026-08-14`, cropcalc использует ту же дату, `case.meta.date_survey=14.08`, HTML показывает 14.08 и claimed 10.08.
Если существующий `score.json` несёт другой, но формально валидный timing contract,
`build_case.py` теперь останавливает сборку и требует повторно запустить SCORE после geo.

## Существующие sanitized fixtures

| Fixture | Claimed | Resolved | Mismatch | Cropcalc | SCORE | Final case/report | Ожидаемо |
|---|---|---|---|---|---|---|---|
| `kukuruza_silos` | 2026-08-20 | 2026-08-20, text | Нет | Словарь результата совпал с baseline целиком | Confidence и applicability core совпали | Дата 20.08, без mismatch-note | Да |
| `kukuruza_zerno` | 2026-09-10 | 2026-09-10, text | Нет | Словарь результата совпал с baseline целиком | Confidence и applicability core совпали | Дата 10.09, без mismatch-note | Да |
| `nut_saratov` | 2025-07-19 | 2025-07-19, text | Нет | Готовой cropcalc fixture нет, расчёт не сравнивался | Confidence и applicability core совпали | Дата 19.07, без mismatch-note | Да |

Для этих трёх наборов изменение ограничено provenance: при регенерации `geo.json` и `score.json` добавляется `timing_schema`, а claimed date теперь сохраняется явно даже без mismatch. Расчётные результаты не изменились.

## Негативное доказательство

`CHECK_CROPCALC.py` намеренно получил два испорченных варианта mismatch fixture:

- weather с `end_date=2026-08-10` вместо resolved `2026-08-14`;
- harvest-window и `limited`, пересчитанные от claimed `2026-08-10`.

Оба варианта были отвергнуты. Эти проверки входят в основной pytest gate.
Дополнительно `weather.py` с явной claimed end-date при наличии другой resolved date
завершился до сетевого вызова и не создал `weather.json`.
