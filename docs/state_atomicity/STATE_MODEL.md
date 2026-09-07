# Модель файлового состояния P0.7C

## Классы artifacts

* Authoritative: влияет на business state или решение. Примеры: `meta.json`,
  `intake.md`, extraction, reasoning, `case.json`, outcome. Допустима только
  atomic publication; corrupt не равен absent.
* Reconstructable derived: воспроизводится из authoritative input. Примеры:
  weather, cropcalc, score, HTML, PDF. Используется atomic publication;
  пересоздание выполняется явно, без эвристического repair.
* Cache: удаление не меняет решение. Примеры: `geo_cache.json`, print photos,
  dashboard thumbnails. Atomic write предпочтителен; cache можно пересоздать.
* Immutable input: после приёма не должен меняться, кроме controlled
  sanitization. Примеры: фото, voice. Используется atomic create; sanitize
  публикует полную замену.
* State marker: управляет workflow. Примеры: analysis, review, approval,
  sending, sent, stuck. Для критических переходов используются typed content
  и exact binding.

## Committed case revision

`case.json` остаётся domain artifact. `publication.json` не дублирует его
схему и не содержит агрономических полей. Он является одной transaction
boundary и фиксирует:

* SHA-256 точного `case.json`;
* роли и имена conclusion/list HTML и PDF;
* SHA-256 каждого файла;
* revision, вычисленный из case hash и списка artifacts;
* время коммита.

Новый render сначала публикует все четыре derived files, затем одним atomic
write публикует manifest. До manifest новая пара не committed. Во время
операции существует `.CASE_MUTATION.json`; approval для такого case запрещён.

Legacy case без `publication.json` остаётся читаемым. Для него revision равен
hash валидного `case.json`, а conclusion PDF должен быть ровно один. Любая
новая штатная перегенерация создаёт manifest.

## Workflow invariants

`APPROVED` содержит exact case revision, case hash, имя conclusion PDF и его
hash. Изменение `case.json`, PDF или manifest делает approval недействительным.

`SENDING` копирует binding approval и добавляет уникальный delivery attempt id.
`SENT` обязан содержать тот же attempt id и binding. `STUCK` сохраняет binding
неоднозначной попытки либо текущей версии.

Безопасные состояния:

1. материал принят, workflow markers отсутствуют;
2. committed publication без approval;
3. valid `APPROVED`, совпадающий с publication;
4. valid `APPROVED` плюс `SENDING` во время одной попытки;
5. valid `APPROVED` плюс `SENT` после подтверждения MAX;
6. valid binding плюс `STUCK`, когда автоматическое продолжение запрещено.

Обнаруживаемые residue:

* `SENT` вместе с `SENDING` после успешного commit до cleanup;
* `.CASE_MUTATION.json` после crash;
* hidden `.casebuild` после crash до directory rename;
* atomic temp после SIGKILL;
* legacy unbound marker;
* marker hash, не совпадающий с publication;
* corrupt typed JSON;
* missing file, на который ссылается `case.json`.

Residue не получает автоматической интерпретации как следующий legal state.

## Concurrent ownership

Все paths под `cases/` разделяют один cross-process `flock`. Single-file
updates используют expected SHA или revision, где конфликт имеет business
смысл. Draft `meta.json` несёт монотонное `_revision`. Два writers одной
прочитанной версии не могут оба молча применить разные изменения.

Case assembly строится в hidden directory и получает человекочитаемый case id
только внутри общего lock непосредственно перед atomic directory rename.
Backup использует тот же lock, поэтому видит состояние между mutations, а не
в середине одного canonical write.
