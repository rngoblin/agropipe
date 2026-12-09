# Безопасная проверка staging и восстановление доступа

Дата: 02.12.2026. Production не менять. Никаких paid canary, MAX send, activation или renewal. Команды ниже предназначены для чтения; не выводить env, `/proc/*/environ`, ключи, DB contents или сырые клиентские логи в отчёты.

Для RC1 и перехода SQLite 5 → 6 использовать [отдельный сценарий приёмки](V7_RC1.md).

## Локальная воспроизводимость

```sh
git clone git@github.com:rngoblin/agropipe.git
cd agropipe
git switch feature/agroscan-v7
git log -1 --oneline
git merge-base --is-ancestor 4ec2393517af9576e2b583fe250001d16b9c4789 HEAD
python3.12 -m venv .venv-v7
.venv-v7/bin/python -m pip install -r requirements-v7.txt
.venv-v7/bin/python -m unittest discover -s tests/v7 -q
```
Нужны системные библиотеки WeasyPrint/Pango. Текущий локальный прогон выполнен существующим `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python`, не новым чистым окружением: 226 PASS. На новом окружении устранить недостающие зависимости, не ослаблять проверки. Использовать synthetic fixtures/disposable DB; не копировать production env/DB. В тестах транспорт замокан; запускать без реальных API secrets.

### Stage 1

- Независимый workflow `V7 offline gate` устанавливает зависимости и прогоняет `tests/v7` в сетевом namespace с очищенным окружением. Для тестов миграции нужна история Git. Общий `Regression gate` распределяет всю коллекцию pytest между шестью группами по 45 минут с отдельными JUnit-отчётами. Итоговый job проверяет отсутствие пропусков и пересечений в выполнении выбранных тестов и результат каждой группы.
- `/livez` проверяет процесс HTTP. `/health` сообщает готовность, состояние worker и наличие HOLD. Ожидаемый worker в состоянии `starting`, `stopped`, `error` или `stalled` даёт 503. Порог отсутствия прогресса по умолчанию — 600 секунд, с учётом сетевых стадий, PDF и ожидания MAX. `handoff_rejected` показывает число отклонённых кейсов за последний проход. Ready при закрытом ingress и выключенных исполнителях означает доступность локальной диагностики.
- Перед испытанием обновления сделать приватную согласованную SQLite-копию, затем выполнить `python -m agroscan_v7.maintenance --database /absolute/private/disposable.sqlite migrate` **на отдельной копии**. Схема 5 сохраняет permits и историю использования. Просроченный неиспользованный permit можно заменить только для `READY` с действующим согласованием, прежними адресатом и PDF и без попыток отправки. `UNKNOWN` повторно не отправляется. Старый runtime со схемой 5 несовместим. Для репетиции отката использовать отдельные тестовые копии, сохраняя события и ledger.
- Новые диагностические файлы содержат метаданные и размер ответа. Ранее созданные `.body` могут содержать персональные данные. Хранить их приватно и применять согласованную политику удаления без чтения или экспорта. Текст и контекст перед провайдером очищаются от распознаваемых контактов. Имена в свободном тексте и контакты в пикселях требуют отдельной оценки. Stage 1 не разрешает передачу реальных данных.

## SSH

```sh
ssh -G agropipe | awk '/^(hostname|port|user|bindaddress|bindinterface|proxycommand|proxyjump|identityfile) /'
ssh -o BatchMode=yes -o ConnectTimeout=10 agropipe true
```
02.12 обе попытки (обычная и `-4`) завершились `Can't assign requested address` до аутентификации. Alias настроен, маршрут был через en0; это не доказательство неверного ключа или падения сервера. Проверить локальный маршрут/VPN и состояние сервера в панели хостинга. Не отключать host-key verification. При изменении адреса/fingerprint сначала подтвердить их по доверенному каналу, затем обновить только соответствующую запись. Нет доступа к панели — запросить у владельца/администратора, не генерировать новые production ключи вслепую.

## После восстановления: только чтение

```sh
ssh -o BatchMode=yes -o ConnectTimeout=10 agropipe 'systemctl --user show agroscan-v7-isolated.service -p ActiveState -p SubState -p FragmentPath -p WorkingDirectory'
ssh -o BatchMode=yes -o ConnectTimeout=10 agropipe 'systemctl show agropipe-bot.service -p ActiveState -p SubState -p WorkingDirectory'
ssh -o BatchMode=yes -o ConnectTimeout=10 agropipe 'curl --fail --silent --show-error --max-time 5 http://127.0.0.1:8077/health'
```
Имена из предыдущего кода, не свежая серверная инвентаризация. Если unit/path отсутствует — выяснить конфигурацию, не создавать замену наугад. Сверить health.release с реальным исходным деревом и unit WorkingDirectory; поле release само по себе задаётся аргументом запуска и не доказывает хеш всех файлов.
Ожидание при истёкшей authority на исправленном релизе: intake disabled, completed handoff disabled, inference_hold=1, delivery_hold=1, financial_hold=true, inference_executor=false, delivery_executor=false. Несоответствие — STOP и запись блокера, не автоматическая «починка» production.

## Подготовка deployment после инвентаризации

Фактические пути из `handoff_deploy.py`: v7 `/home/nikita/agroscan-v7`, DB `state/pilot.sqlite`; legacy release `/home/nikita/agropipe-r10/releases/12b81869e832fc7e04408f7f6f72b7cae39ab59c`; v6 cases/state в `/home/nikita/agropipe`. Они требуют сверки, это не команда развёртывания.
Собрать из проверенного SHA пакет кода без env/state/DB/медиа; проверить pinned dependencies и hashes. Backup SQLite через backup API (не копирование активного WAL без согласования), приватные права, восстановление только в отдельную staging DB. Новую версию сначала запускать с mock transport и без production credentials/источников, на отдельном loopback порту. Сверить health, истечение authority, restart и offline четыре фото. Записать deploy/rollback команды по фактической конфигурации и отрепетировать на staging.
Не выполнять `handoff_operator activate`, `handoff_deploy --owner-approved` или старые live/canary scripts. Activation в коде снимает HOLD, поэтому даже слово preflight не делает весь модуль безопасным для произвольного запуска. `handoff_deploy.check()` читает приватные конфигурации и делает запрос баланса; для простой диагностики достаточно health и unit properties.

## Rollback

Сохранить v6.6 release и Server B, guard/ownership и историю принятых событий. Сначала остановить новые handoff/claims и удержать inference/delivery, разобраться с in-flight/UNKNOWN; не отправлять их повторно. Откат кода не должен возвращать старую DB поверх новых событий или снова отдавать v7-owned кейсы в legacy inference. Точные production команды пока **не VERIFIED**; изолированный rollback из прошлой передачи не заменяет проверку текущего сервера.
