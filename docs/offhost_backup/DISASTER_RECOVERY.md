# P0.7D · disaster recovery и остаточные риски

## Если Server A исчезнет сейчас

Для восстановления нужны пять независимых составляющих:

| Составляющая | Recovery source | Не находится только на Server A |
|---|---|---|
| Authoritative data | encrypted off-host object на Mac | да |
| Encryption key | Mac private key или encrypted iCloud recovery export + passphrase | да |
| Source/release | local Git checkout и recovery Git bundle в iCloud | да после создания bundle |
| Runtime secrets | отдельный operator-managed secret source | должны подтверждаться отдельно |
| Deployment knowledge | tracked `deploy/` и `docs/` | да после recovery bundle |

Публичный сертификат сам по себе backup не расшифровывает. Server A private key не имеет.

## Single points of failure

* Потеря Mac одновременно с недоступностью iCloud recovery export или его passphrase уничтожает возможность расшифрования.
* Потеря отдельного secret source для MAX/dashboard не уничтожает data, но задерживает восстановление сервиса.
* До разрешённого push последние production commits не гарантированно находятся в origin. Поэтому exact Git bundle должен копироваться в iCloud recovery directory при каждом закрытом этапе.
* Hourly LaunchAgent работает только когда Mac включён и пользовательская сессия загружена. Dashboard делает backup stale через 26 часов, поэтому такой простой механизм не создаёт ложный green status.
* SSH credential scheduled job пока использует существующий operator SSH alias. Отдельный forced-command backup credential снизит blast radius, но не блокирует восстановимость Server A.
* CMS AES-GCM защищает от изменения ciphertext. Receipt hash сам по себе не является подписью отправителя. Полная замена объекта лицом, которое имеет публичный сертификат и write access к destination, не покрыта отдельной server signing identity. Write access к destination должен оставаться только у operator account.

## Что не считается доказанным

Off-host backup не заменяет Server B, OpenAI provider, managed object storage, HA или автономный production process. Он закрывает потерю authoritative Server A data для controlled demo и operator-driven pilot.

## Регулярная проверка

* hourly: encrypted pull, decryptability и full integrity verification;
* daily: dashboard age и warning review;
* monthly: isolated restore drill на newest verified object;
* при rotation или release boundary: новый backup, restore drill, recovery Git bundle и проверка encrypted key export.

Любой restore drill записывает backup ID, source path, destination root, file count, SQLite result, scanner result, measured RPO/RTO и error codes без client content.
