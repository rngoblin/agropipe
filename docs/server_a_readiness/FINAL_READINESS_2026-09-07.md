# Server A final readiness

Дата проверки: 07.09.2026.

Область проверки: только production Server A, локальная операторская панель и
внехостовое восстановление. Server B, OpenAI, Anthropic и реальные клиентские
отправки не использовались.

## Итог

**SAFE FOR CONTROLLED OPERATOR-DRIVEN PILOT**

Server A выдержал реальную перезагрузку хоста, автоматически поднял критические
службы, принял после перезагрузки тестовые MAX события и фотографию, подавил точный
дубль без второй бизнес-мутации и создал новую проверенную зашифрованную копию вне
VM. Авторизованная панель после перезагрузки открыла Overview, Cases, case detail,
Ingress, System и Audit с HTTP 200. Необъяснимых изменений production case state
нет.

Этот verdict относится только к управляемой демонстрации и пилоту с оператором.
Он не означает готовность полностью автономного AI продукта: Server B и provider
runtime ещё отсутствуют.

## 1. P0.7E-CLOSE

Статус: PASS.

Production acceptance выполнен на commit
`d0fc573fcdcf916b848715f3c8969036282a39b1` и закрыт commit
`47ef250`.

Подтверждено:

* оператор вошёл через SSH tunnel, пароль не получался и не логировался;
* Overview, Cases, case detail, Ingress, System и Audit открылись без 5xx;
* synthetic case `2026-09-07_001` классифицирован как TEST;
* единственная case mutation классификации – `operator_metadata.json` mode `0600`;
* backend не разрешил client delivery для TEST;
* read-only scanner завершился с нулём findings и без repair;
* audit содержит started и success для классификации и scanner action;
* полная audit hash chain валидна;
* dashboard restart занял 5,920 секунды и инвалидировал старую сессию;
* bot PID при dashboard restart не изменился;
* dashboard слушает только loopback;
* публичный `/dashboard` вернул 404;
* hardened dashboard unit не установлен из-за отсутствия noninteractive sudo,
  privilege boundary не обходилась.

## 2. Зашифрованная внехостовая копия

Статус P0.7D: PASS.

Архитектура:

* Server A создаёт согласованный recovery snapshot под case lock;
* активная SQLite WAL database копируется через SQLite backup API;
* snapshot шифруется OpenSSL CMS с AES-256-GCM;
* Server A содержит только public certificate;
* private key mode `0600` находится на операторском Mac;
* encrypted recovery key и полный Git bundle хранятся отдельно в iCloud;
* destination class – `operator_mac_off_host`;
* hourly LaunchAgent имеет interval 3600 секунд, overlap lock и fail-closed status;
* retention сохраняет hourly, daily, weekly и monthly verified generations согласно
  документированной политике;
* неуспешная попытка не заменяет `last_verified` и не удаляет предыдущую good copy.

Последняя копия после reboot:

* backup ID – `agropipe_20260907T080506Z_bba2997c`;
* Server A commit – `a2608253feb98c52dad9e84913405e04a95706c9`;
* files – 12;
* compressed size – 43 654 bytes;
* encrypted size – 44 215 bytes;
* snapshot и encryption – 2,361 секунды;
* transfer – 6,118 секунды;
* полная verification – 0,096 секунды;
* полный цикл – примерно 10,7 секунды;
* observed RPO при verification – 5,969 секунды;
* LaunchAgent runs – 4, last exit code – 0;
* private key files на Server A – 0.

## 3. Restore drill

Статус: PASS.

Настоящее восстановление выполнено из off-host ciphertext
`agropipe_20260907T073844Z_4bc19854` с отдельным private key в изолированный
disposable root. Локальные production `cases/` источником восстановления не были.

Результаты:

* file count – 12;
* все manifest checksums совпали;
* SQLite `quick_check=ok`;
* audit chain – valid;
* case scanner – clean;
* ожидаемые TEST case и draft присутствовали;
* фактический RPO при drill – 50,966 секунды;
* verification RTO – 0,020 секунды;
* wall time drill – 0,12 секунды;
* modified ciphertext – fail closed с `cipher_hash_mismatch`;
* truncated ciphertext – fail closed с `cipher_size_mismatch`;
* wrong private key – fail closed с `decrypt_failed`.

Три disposable plaintext-каталога restore и negative tests окончательно удалены
07.09.2026. Другие элементы пользовательской Корзины не затрагивались.

## 4. Реальная перезагрузка Server A

Статус: PASS.

До reboot в 07:59 UTC:

* pending ingress – 0;
* `SENDING` – 0;
* `STUCK` – 0;
* active case mutation – 0;
* off-host backup был свежим и verified;
* checkout – `a2608253feb98c52dad9e84913405e04a95706c9`, tracked-clean;
* bot, dashboard и nginx были active и enabled.

После reboot:

* новый boot ID – `c6e6e353-8c23-4a1e-bf01-ee9be6df4923`;
* полный host startup – 10,320 секунды;
* kernel – 1,323 секунды;
* initrd – 2,493 секунды;
* userspace – 6,504 секунды;
* bot поднялся автоматически с новым PID 897;
* dashboard поднялся автоматически с новым PID 898;
* nginx поднялся автоматически с новым PID 963;
* failed units – 0;
* recovery actions вручную не потребовались.

Последующая проверка независимости служб:

* dashboard restart: PID 1886 стал 2107, bot PID 897 не изменился;
* dashboard recovery по journal – примерно 5,758 секунды;
* bot restart: PID 897 стал 2217, dashboard PID 2107 не изменился;
* bot recovery по journal – примерно 5,761 секунды;
* case и draft state при обоих restart не изменились.

## 5. Панель после reboot

Статус: PASS.

Старая authenticated session после reboot оказалась недействительной и вернулась
на `/login`. Новый operator login записан в audit как success.

Production journal подтвердил HTTP 200 после reboot для:

* `/` – Overview;
* `/cases` – Cases;
* `/cases/2026-09-07_001` и thumbnails – case detail;
* `/inbox` – Ingress, в том числе после MAX smoke;
* `/system` – System;
* `/audit` – Audit.

## 6. MAX smoke после reboot

Статус: PASS.

Использована отдельная тестовая сессия и текст
`P0.7F TEST 2026-09-07`. Реальный клиент не использовался.

Последовательность:

1. Текстовый `message_created` принят и обработан за 141 ms.
2. Одно безопасное изображение принято и обработано за 52 ms.
3. Тестовый `message_callback` принят и обработан за 213 ms.
4. Bot handler, включая ответ через MAX API, завершился успешно.
5. Draft содержит 1 фото и 1 текст: 4 служебных и пользовательских файла,
   19 242 bytes.
6. При одном фото submit пошёл в штатный recount path, case не собирался и client
   delivery не запускался.
7. События и новый draft отобразились через production dashboard data path.

Ledger изменился ожидаемо:

* processed events – с 7 до 10;
* accepted metric – с 7 до 10;
* pending – 0;
* failed – 0.

Точный повтор тестового текстового webhook через authenticated loopback path:

* HTTP – 200;
* response status – `duplicate`;
* accepted delta – 0;
* event rows delta – 0;
* duplicate metric delta – 1;
* draft fingerprint – unchanged;
* второй business mutation отсутствует.

Итог ledger: 10 processed events, 4 duplicates, SQLite `quick_check=ok`.

Live voice после reboot не проверялся, потому что он не является обязательным для
текущего demo scope. Voice path остаётся покрыт hermetic regression tests.

## 7. Финальное состояние системы

Слепок 07.09.2026 08:24 UTC:

* checkout – `a2608253feb98c52dad9e84913405e04a95706c9`, tracked-clean;
* bot – active, enabled, PID 2217, `/health` HTTP 200, version 1.2;
* dashboard – active, enabled, PID 2107, loopback login HTTP 200;
* nginx – active, enabled, PID 963;
* failed units – 0;
* scanner – 1 committed case, 1 draft, 0 findings;
* audit – 11 rows, complete hash chain valid;
* `SENDING` – 0;
* `STUCK` – 0;
* active mutations – 0;
* root filesystem – ext4, 77 GiB total, 73 GiB free, 6 percent used;
* timezone – UTC;
* NTP synchronized – yes.

Expected listeners:

* public – 22, 80, 443;
* monitoring – 10050, existing Zabbix deployment;
* loopback only – bot 8000, dashboard 8080, local resolver 53.

Public checks:

* `/health` – HTTP 200;
* `/dashboard` – HTTP 404.

## 8. Security boundary

Подтверждено на actual Server A:

* dashboard имеет локальную аутентификацию и не опубликован nginx;
* webhook требует `X-Max-Bot-Api-Secret`, сравнение constant time;
* provider calls на Server A отсутствовали;
* OpenAI SDK отсутствует;
* Anthropic SDK отсутствует;
* provider credentials и provider endpoint configuration отсутствуют;
* Server B отсутствует;
* private backup key на Server A отсутствует.

## 9. Regression

Exact production commit `a2608253feb98c52dad9e84913405e04a95706c9`
проверен в disposable Git archive:

* tests – 247 passed;
* failed – 0;
* warning – 1 known Starlette deprecation;
* duration – 34,51 секунды;
* temporary archive удалён после прогона.

Первая archive attempt остановилась на safety precondition до выполнения тестов,
потому что чистый `git archive` не содержит Git metadata. Повторный disposable
archive получил только локальный временный Git baseline, после чего весь gate прошёл.

Текущий local main дополнительно проверен:

* tests – 248 passed;
* failed – 0;
* warning – тот же known Starlette deprecation;
* duration – 35,04 секунды;
* tracked tree и реальные `cases/` не изменились.

Server A проверен production-safe probes, без установки pytest и dev dependencies.

## 10. Финальный safety fingerprint

Последняя verified off-host copy после reboot использована как независимый baseline.

* committed case files в backup – 8;
* committed case files на Server A после smoke – 8;
* canonical committed fingerprint в обоих местах –
  `7e6bee103bd99211653da98f576542854f86209d8a0c0527d7f069b3b3cd799c`;
* pre-existing draft – 1 file, 82 bytes, fingerprint до и после
  `88f5c9ef7a817b3c92f2e9883a3902759c5c8c246ad9e2d9318002bec7118c9a`;
* новая mutation – только synthetic test draft, 4 files, 19 242 bytes;
* audit изменился только ожидаемыми login и operator records;
* backup metadata изменился только новой verified generation;
* unexplained client-case mutation – 0;
* real client sends – 0.

## 11. Оставшиеся findings

### CRITICAL

Нет.

### HIGH

1. Production bot и dashboard работают от одного Unix user `nikita`. Versioned
   hardened dashboard unit и дополнительные sandbox directives фактически не
   установлены из-за отсутствия noninteractive sudo. Текущие unit не имеют
   `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem` и отдельной service identity.
2. Repo logrotate policy существует, но `/etc/logrotate.d/agropipe-bot` не
   установлен. Historical `webhook.log` содержит прежние персональные поля;
   текущий durable ingress уже не пишет raw authenticated body, но retention старого
   файла остаётся ручным риском privacy и заполнения диска.
3. Nginx vhost, certificates, cron и установка systemd unit всё ещё не собираются
   одним idempotent deployment process. Host можно восстановить по документации,
   backup и Git bundle, но остаются ручные шаги и риск configuration drift.
4. Durable ingress и atomic case mutation предотвращают тихую потерю и повтор, но
   ledger transition и filesystem business mutation не являются одной общей
   транзакцией. Crash после начала mutation переводится в terminal ambiguous и
   требует операторской сверки. Для автономного масштаба нужен transactional
   outbox или эквивалентный reconciliation contract.

### MEDIUM

1. Audit hash chain включена в off-host backup, но не имеет независимого внешнего
   timestamp или signature anchor. Она обнаруживает локальную порчу, но не доказывает
   авторство против полного компромисса Server A до следующего backup.
2. Public nginx конфигурация остаётся шире webhook surface: default root page и
   version disclosure ранее были зафиксированы, explicit rate limits и timeouts не
   установлены. Dashboard при этом наружу не опубликован.
3. `origin/main` отстаёт от local main по сознательной политике запрета push без
   отдельного разрешения. Независимый Git bundle содержит production commit, но
   release propagation пока не автоматизирован.

### LOW

1. Live voice smoke после reboot не выполнялся. Это не блокирует текущий demo scope,
   а кодовый path покрыт тестами.
2. Regression gate содержит одно известное Starlette TestClient deprecation warning.

HIGH findings не создают silent loss, unauthenticated control plane, public dashboard
или unrecoverable backup. Для пилота они принимаются только при сохранении ручного
операторского контроля и мониторинга.

## 12. Git и следующий этап

Перед этим документом:

* local main – `575e847`, на 10 commits впереди и на 0 позади `origin/main`;
* production checkout – `a2608253feb98c52dad9e84913405e04a95706c9`;
* `origin/main` – `684355f`;
* production commit входит в independent Git bundle;
* unrelated untracked files не менялись и не добавлялись;
* push не выполнялся.

После commit этого документа local main будет на 11 commits впереди и на 0 позади
`origin/main`.

Улучшение Server A на этом этапе следует остановить. Следующая крупная работа –
REAL SERVER B STAGING. Её нельзя начинать автоматически: нужны отдельная задача и
явное решение владельца. OpenAI и Server B в рамках этого gate не подключались.
