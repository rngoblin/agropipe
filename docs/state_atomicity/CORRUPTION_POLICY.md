# Политика corruption и quarantine

## Три разных результата чтения

Critical reader обязан различать:

* absent – artifact действительно не создан;
* valid – parse и contract validation прошли;
* corrupt – path существует, но bytes, JSON, schema или binding неверны.

Corrupt не преобразуется в `{}`, zero attempts, новый draft, unapproved или
unsent. Исключение поднимается до business boundary, scanner создаёт finding,
dashboard показывает стадию `повреждён`.

## Quarantine

`case_state.quarantine_artifact` выполняется только по явному решению
оператора. Artifact перемещается в `cases/_quarantine/<uuid>_<name>/`.
Сохраняются исходные bytes как `artifact.corrupt` и `record.json` со значениями:

* исходный case и path;
* время обнаружения;
* validation failure;
* SHA-256 и size;
* требуемое operator action;
* статус операции.

Evidence не удаляется и не редактируется. Scanner никогда не вызывает
quarantine автоматически.

## Severity

* CRITICAL – corrupt authoritative JSON, incomplete publication, interrupted
  mutation, approval или delivery binding mismatch;
* HIGH – legacy unbound marker, abandoned temp, missing referenced artifact,
  draft count mismatch, cleanup residue;
* MEDIUM – reconstructable derived или health marker с явным fallback;
* LOW – cache, который можно безопасно пересоздать.

Legacy unbound marker остаётся HIGH для совместимости чтения исторических
cases, но новый delivery loop не использует его для отправки: требуется новое
exact approval.

## Repair

Допустимый repair создаёт новый validated artifact штатным writer либо
восстанавливает точные bytes из проверенного backup. Ручное редактирование
corrupt JSON на месте и автоматическое угадывание пропущенных полей запрещены.
