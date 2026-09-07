# Контракт atomic write

Canonical implementation находится в `state_atomicity.py`.

## Алгоритм single-file publication

1. Полный payload сериализуется до изменения final path.
2. Writer получает cross-process exclusive lock.
3. Если задан expected SHA, он сравнивается с текущей версией.
4. Temp получает имя `.filename.<random uuid>.tmp` в той же директории.
5. Temp создаётся exclusive с mode 0600.
6. Все bytes записываются, stream flush выполняется полностью.
7. Выполняется `fsync` temp file.
8. JSON повторно parses и проходит существующий P0.3 validator, если он задан.
9. `os.replace` атомарно меняет directory entry.
10. Выполняется `fsync` parent directory.

При initial create final либо отсутствует, либо полностью валиден. При failed
overwrite старый final остаётся валиден до replace. Ошибка directory fsync
после replace возвращается как `AtomicDurabilityUncertain` с явным признаком,
что новый final уже целый, но гарантия сохранения directory entry после потери
питания не подтверждена.

## API

* `atomic_write_bytes` – immutable inputs и полностью сгенерированные bytes;
* `atomic_write_text` – UTF-8 text с проверкой декодирования;
* `atomic_write_json` – serialization, optional existing validator, parse temp;
* `atomic_append_text` – lock, read old, publish old plus append как новый file;
* `atomic_update_json` – read, update callback и publish под одним lock;
* `atomic_publish_generated` – renderer, ffmpeg, tar и другие file generators;
* `atomic_unlink` – удаление marker с directory fsync;
* `case_tree_lock` – короткие multi-file commit и backup snapshot.

Default overwrite допустим только там, где caller сознательно публикует
текущую полную derived version. Business conflicts используют
`expected_sha256`, `_revision`, create-only precondition или immutable name.

## Fault injection points

Primitive предоставляет deterministic hook:

* `before_temp_open`;
* `after_temp_open`;
* `during_temp_write`;
* `after_temp_write`;
* `after_file_fsync`;
* `after_validation`;
* `before_replace`;
* `after_replace`;
* `after_directory_fsync`.

Hook применяется только тестами. Production не включает timing sleeps и не
содержит скрытого режима случайного kill.

## Что primitive не обещает

Он не делает filesystem transaction для десяти независимых файлов. Для такой
операции нужен один atomic manifest или mutation marker. Он также не решает
доставку MAX exactly once: после неопределённого сетевого результата сохраняется
`SENDING` и создаётся `STUCK`, автоматический resend запрещён.
