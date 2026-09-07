# Инвентаризация записей состояния P0.7C

Инвентаризация выполнена по production-коду commit `5682fec` до исправлений и
сверена с итоговым кодом P0.7C. Тестовые фикстуры и песочница визуального
шаблона не являются production writers. Код Server B также не входит в P0.7C:
он не развёрнут на Server A и его изменение прямо запрещено границами задачи.

Обозначения классов: `A` – authoritative, `D` – пересоздаваемый derived,
`C` – cache, `I` – immutable input, `M` – workflow marker.

Порядок полей реестра: artifact или группа, writer, операция, класс, состояние
до P0.7C, fsync до P0.7C, несколько writers, поведение при частичной записи до
P0.7C, риск, состояние после P0.7C.

```text
| `_draft/<user>/meta.json` | `intake.save_meta` | create, overwrite | A | truncate и write | нет | callbacks, потенциально процессы | битый JSON читался как новое или пустое состояние | CRITICAL | atomic JSON, revision precondition, общий lock |
| `_draft/<user>/text.txt` | `intake.append_text` | append | I | append in place | нет | callbacks | оборванная строка | HIGH | atomic append |
| `_draft/<user>/photo_hashes.json` | `intake._photo_is_duplicate` | create, overwrite | A | truncate и write | нет | callbacks | потеря дедупликации или ложный дубль | HIGH | atomic update под lock, mismatch виден scanner |
| `_draft/<user>/photos/*` | `intake.save_photo` | create | I | direct bytes | нет | callbacks | final мог быть неполным | CRITICAL | atomic create, mode 0600 |
| `_draft/<user>/voice*` | `intake.save_voice_raw` | create | I | direct bytes | нет | callbacks | final мог быть неполным | CRITICAL | atomic create, mode 0600 |
| `_draft/_last_case/*.json` | `intake.record_last_case` | create, overwrite | A | truncate и write | нет | bot | порча трактовалась как отсутствие | HIGH | atomic JSON, corrupt fail closed |
| `photos/*` при досыле | `intake.append_photo_to_case` | create, затем sanitize | I | direct bytes и in-place Pillow save | нет | bot | частичное фото, разрыв EXIF index | CRITICAL | atomic create, atomic sanitize, mutation marker |
| `voice*.mp3` при досыле | `intake.append_voice_to_case` | create | I | direct raw и direct ffmpeg target | нет | bot | неполный audio final | HIGH | same-directory generated temp и atomic publish |
| `intake.md` | assembly, append, count update | create, append, overwrite | A | direct write и append | нет | bot, operator | обрыв или lost update | CRITICAL | atomic text, mutation marker при досыле |
| новая папка case | `intake.assemble_case` | multi-file create | A, I | видимая папка заполнялась постепенно | нет | bot | читатели видели половину кейса | CRITICAL | hidden `.casebuild`, validate/build, atomic directory rename, directory fsync |
| `photo_exif.json` | `exif_extract.update_case_file` | create, merge overwrite | A | read, merge, truncate | нет | intake, manual CLI | lost update, invalid JSON | CRITICAL | atomic update под lock |
| `extraction.json`, `reasoning.json` | `llm_execution.storage` | immutable create, correction | A | exclusive create; correction temp без directory fsync | file частично | execution, correction | correction durability и predictable temp | CRITICAL | canonical create, CAS correction, file and parent fsync |
| `geo.json` | `geo.py` | create, overwrite | A | shell redirect из stdout | нет | operator | truncate до запуска | HIGH | CLI сам валидирует и атомарно пишет |
| `weather.json` | `weather.resolve` | create, overwrite | D | truncate и write | нет | operator | битый cache блокировал или искажал следующий run | HIGH | typed atomic JSON |
| `cropcalc.json` | `CROPCALC.py` | create, overwrite | D | truncate и write | нет | operator | invalid intermediate | HIGH | typed atomic JSON |
| `score.json` | `reasoning/SCORE.py` | create, overwrite | D | truncate и write | нет | operator | invalid intermediate | HIGH | typed atomic JSON |
| `case.json`, `case_en.json` | `build_case.py` | create, overwrite | A | validate in memory, затем truncate | нет | operator | старый valid терялся | CRITICAL | P0.3 validator на temp, atomic publication |
| `screening_case*.json` | `screening/build_screening.py` | create, overwrite | D | truncate и write | нет | operator | invalid derived file | MEDIUM | atomic JSON |
| transcripts `*.txt` | `transcribe.py` | create, overwrite | D | truncate и write | нет | operator | half transcript | MEDIUM | atomic text |
| sanitized photo | `resize_photos.resize_one` | overwrite | I | Pillow save in place | нет | intake, operator | исходный кадр мог стать нечитаемым | CRITICAL | encode полностью в memory, atomic bytes |
| `photos/_print/*.jpg` | `template.render` | create, overwrite | C | Pillow save direct | нет | renderer | битый cache | LOW | atomic bytes, cache безопасно пересоздаётся |
| conclusion и list HTML/PDF | `template.render` | create, overwrite | D | direct HTML и WeasyPrint target | нет | operator | старый файл терялся, пара могла смешаться | CRITICAL | каждый файл atomic, пара фиксируется `publication.json` |
| `publication.json` | `case_state` | create, overwrite | A | отсутствовал | нет | renderer | commit угадывался по набору файлов | CRITICAL | один atomic commit manifest с hashes |
| `ANALYSIS_STARTED` | `mark_analysis_started`, renderer | create, delete | M | direct write и unlink | нет | operator | half JSON или раннее снятие | HIGH | atomic create; снимается только после publication commit |
| `NEEDS_REVIEW` | `build_case`, renderer | create, append | M | direct write и append | нет | два этапа | marker мог исчезнуть или оборваться | HIGH | atomic text и atomic append |
| notification и stale markers | `intake` | create, overwrite, delete | M | direct text | нет | bot | повтор или пропуск уведомления | MEDIUM | atomic create/write/delete |
| `APPROVED` | `intake.approve_case` | create, overwrite | M | timestamp без связи с artifact | нет | owner callback | старое approval применялось к новому PDF | CRITICAL | atomic typed marker с exact revision и PDF hash |
| `delivery_attempts.json` | `intake._bump_attempts` | increment overwrite | A | read, increment, truncate | нет | delivery loop | corrupt трактовался как zero | CRITICAL | atomic update, corrupt fail closed |
| `SENDING`, `SENT`, `STUCK` | delivery loop | create, overwrite, delete | M | разнородный text и JSON | нет | delivery loop, operator | ambiguous transition без artifact binding | CRITICAL | typed atomic markers с revision, PDF hash, attempt id |
| `_outcome_pending/*.json` | outcome dialogue | create, overwrite, delete | A | truncate и write | нет | callbacks | опрос тихо считался отсутствующим | HIGH | atomic JSON, corrupt scanner finding |
| `outcome.json` | `intake.finalize_outcome` | create, overwrite | A | validate, затем truncate | нет | callbacks | ответ мог пропасть или стать invalid | CRITICAL | typed atomic JSON, reader fail closed |
| `outbound_token.json` | `outbound` | create once | A | direct write с race | нет | package builders | два псевдонима или half JSON | CRITICAL | atomic create, conflict retry, strict read |
| privacy review markers | `outbound` | create, transition, delete | M | direct JSON/text | нет | operator, builder | stale или half review state | HIGH | atomic JSON/text, detectable recovery residue |
| `heartbeat.txt`, failure и disk markers | bot, notifier | overwrite, create, delete | M | direct text | нет | service processes | ложная health картина | HIGH | atomic text and delete |
| `webhook.log` | `bot._log` | append | A audit log | append in place | нет | workers | оборванная запись | MEDIUM | atomic append with secret redaction preserved |
| backup archive, manifest, exclude list | `backup_cases` | create, copy | D recovery | tar and direct sidecars | нет | cron, post-SENT | archive и manifest могли видеть разные revisions | CRITICAL | shared case-tree lock, atomic outputs, incomplete cases skipped |
| backup health markers | `backup_cases` | overwrite, create, delete | M | direct text | нет | backup runs | ложная health картина | MEDIUM | atomic text and delete |
| dashboard thumbnails | `dashboard.thumbs` | create cache | C | Pillow direct | нет | HTTP requests | битый thumbnail | LOW | generated temp and atomic publication |
| `geo_cache.json` | `geo._save_cache` | merge overwrite | C | truncate и write | нет | CLI runs | cache corruption | MEDIUM | atomic merge update |
```

## Состояние вне `cases/`

P0.7B ingress ledger находится в SQLite и использует database transactions,
durable dedupe и restart recovery. P0.7C его формат не меняет. Temporary
semantic-check files в `llm_execution/stages.py` живут только внутри
`TemporaryDirectory`, не являются authoritative и никогда не публикуются
читателям. Файлы Server B не изменялись.

## Итог риска

На baseline найдено 39 production групп записи, из них 18 с уровнем
CRITICAL, 13 HIGH, 6 MEDIUM и 2 LOW. Все CRITICAL и HIGH single-file
publication paths Server A теперь используют canonical primitive либо
атомарный directory commit. Остаточные multi-file окна не скрываются:
их обозначает `.CASE_MUTATION.json`, а scanner и dashboard блокируют
интерпретацию незавершённой версии как готовой.
