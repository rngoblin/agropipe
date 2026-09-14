# Extraction output privacy contract

Статус: обязательный контракт для `agro.extraction/v2.0` и Server B result
privacy gate. Аудит выполнен после физического owner-only кейса
`2026-09-14_005`; отвергнутый provider body не восстанавливался и не
сохранялся.

## Классы полей

- **A — структурированный агрономический факт.** Закрытый enum, число, дата,
  boolean, ссылка на наблюдение или ограниченное имя файла.
- **B — обезличенный агрономический текст.** Свободная строка разрешена только
  для наблюдений, качества материалов, пробелов и агрономической логики. Каждое
  такое значение независимо сканируется B-side result privacy gate.
- **C — identity-capable.** Значение удалено либо структурно ограничено так,
  чтобы личность нельзя было вернуть.

| Путь | Класс | Правило |
|---|---:|---|
| `schema`, `event_type` | A | закрытые значения |
| `timing.*.value`, `lag_days` | A | ISO-даты и число |
| `identification.crop.value/latin/basis` | B | культура и морфологическое основание; без OCR/личности |
| `identification.phase.value/bbch/basis` | B | фаза и морфология; без идентификаторов |
| `identification.cultivar.value` | B | агрономическое название сорта допустимо; контакты и организация запрещены |
| `identification.region.value` | C | только уровень области; более точная география отвергается |
| `identification.stand_state.*` | B | обезличенное состояние посева |
| `field_context.farm` | C | только `value=null, confidence=0, source=null` |
| `field_context.field` | C | только `value=null, confidence=0, source=null` |
| `field_context.area_ha`, `sowing_date`, `harvest_target` | A | число, дата или закрытый enum |
| `field_context.predecessor` | B | только культура/тип предшественника |
| `field_context.treatments[].what/value/note` | B | препарат, дата, норма и агрономическая заметка; без поставщика, хозяйства и контакта |
| `counts[].value/metric/source` | A | число и закрытые значения |
| `counts[].what/unit/how` | B | обезличенное описание измерения |
| `frames[].slot/usable/persons_in_frame/contains` | A | закрытые значения и ссылки |
| `frames[].file` | C | только provider-safe имя: слот, `NNN.jpg`/`img_NN.jpg` для старых fixtures или `media_NNN.jpg` |
| `frames[].quality_note/scale_reference` | B | качество и масштаб без OCR-копирования |
| `observations[].id/morphotype/frames/confidence/source` | A | закрытые значения |
| `observations[].what/appearance/location/size/count.note/freshness/note` | B | обезличенная морфология, место на растении, размер и подсчёт |
| `checked_absent[].what/where/note` | B | обезличенный протокол осмотра |
| `not_checked[].what/why` | B | обезличенный пробел осмотра |
| `raw_tensions[].a/b` | A | ссылки `obs_NN` |
| `raw_tensions[].fact/note` | B | только противоречащие агрономические факты |
| `evidence_flags.*` | A | boolean, count или закрытый partial flag |
| `gaps[]`, `followup_question` | B | обезличенные пробелы и один агрономический вопрос |
| `media_meta.*` | A/B | legacy metadata; `note` сканируется как B, EXIF-флаги не содержат значения метаданных |

## Provider и durable A contracts

Новый provider output проверяется строгим `ExtractionV2`: `farm` и `field`
могут быть только подавленными null-фактами, а `frames[].file` — только
canonical B filename. Тот же класс непосредственно формирует strict Responses
API schema.

Durable A-side loader использует отдельный `StoredExtractionV2`. Он нужен для
чтения неизменяемых v2.0 артефактов, принятых до hardening, и локальных имён
working-media после A reconciliation. Этот совместимый loader не участвует в
проверке нового provider output: B stage validator использует строгий
`ExtractionV2`, а result privacy gate остаётся обязательным после structural и
semantic validation.

## Placeholder policy

Квадратные маркеры `[FARM]`, `[FIELD]`, `[PERSON]`, `[ORGANIZATION]`,
`[CONTACT]`, `[ADDRESS]` и родственные значения разрешены только в
обезличенном входе A→B. Они обозначают факт удаления span и не являются
допустимым содержимым результата. Extraction и reasoning должны употреблять
нейтральные слова `хозяйство`, `поле`, `растение`, `объект`; bracket placeholder
в результате получает категорию `placeholder_echo` и блокирует весь результат.

## Safe rejection evidence

При отказе B удаляет structured output и не передаёт строку на A. Подписанный
результат содержит только JSON path, имя schema field, stage, безопасные rule и
category, JSON type, длину и SHA-256 значения. Эти данные входят в checksum,
durable B result, accepted A result и owner workflow timeline.
