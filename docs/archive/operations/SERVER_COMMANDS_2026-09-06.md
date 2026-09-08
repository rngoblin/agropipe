# Команды для сервера

Шпаргалка. Всё, что нужно для повседневной работы с конвейером.

Сервер: `/home/nikita/agropipe`, пользователь `nikita`.
Интерпретатор – **всегда** `.venv/bin/python`, не голый `python3`: в системном питоне
нет ни WeasyPrint, ни остальных зависимостей.

---

## 1. Подключение

```bash
ssh agropipe
```
Зайти на сервер. Если алиас не настроен – `ssh nikita@<IP>`.

```bash
cd /home/nikita/agropipe
```
Первое, что делаешь после входа. Почти все команды ниже работают только отсюда:
в домашней папке нет ни `.git`, ни `.venv`.

```bash
exit
```
Выйти обратно на мак. Или `Ctrl+D`.

---

## 2. Панель конвейера

```bash
ssh -L 8080:127.0.0.1:8080 agropipe
```
**Выполняется на маке, не на сервере.** Открывает туннель: пока это окно терминала
живо, панель доступна в браузере по `http://localhost:8080`. Закроешь окно – туннель
закроется.

```bash
sudo systemctl status agropipe-dashboard --no-pager | head -5
sudo systemctl restart agropipe-dashboard
```
Проверить и перезапустить панель. Панель ничего не меняет в данных, перезапускать её
безопасно в любой момент.

---

## 3. Служба бота

```bash
sudo systemctl status agropipe-bot --no-pager | head -10
```
Жив ли бот. Ищи `active (running)`. Если `failed` или `inactive` – см. логи ниже.

```bash
sudo systemctl restart agropipe-bot
```
Перезапустить. Нужно после каждого `git pull`, который менял `bot.py` или `intake.py` –
иначе в памяти останется старый код.

```bash
sudo systemctl stop agropipe-bot
sudo systemctl start agropipe-bot
```
Остановить и запустить по отдельности. Останавливать имеет смысл перед чисткой `cases/`,
чтобы бот не писал туда во время работы.

---

## 4. Логи

```bash
sudo journalctl -u agropipe-bot --since "30 min ago" --no-pager | tail -40
```
Что делала служба за последние полчаса. Здесь видно запуски, остановки, входящие
запросы и трейсбеки при падении. Интервал меняется: `"1 hour ago"`, `"today"`,
`"2026-09-06 08:00"`.

```bash
sudo journalctl -u agropipe-bot -f
```
Смотреть лог в реальном времени. Полезно, когда пишешь боту и хочешь видеть, что
происходит. Выход – `Ctrl+C`.

```bash
tail -50 webhook.log
```
Входящие обновления от MAX целиком, как они пришли. Здесь лежат тексты сообщений,
нажатия кнопок и ошибки доставки.

```bash
grep -A12 "delivery_error" webhook.log | tail -15
```
Последняя ошибка доставки с телом ответа платформы. `-A12` – показать 12 строк после
совпадения, иначе трейс обрежется на середине.

```bash
grep -c "update_type" webhook.log
```
Сколько всего обновлений принято. Быстрый способ понять, идёт ли трафик.

---

## 5. Обновление кода

```bash
git pull
```
Забрать изменения. Должно писать `Fast-forward` или `Already up to date`.
Если ругается на локальные изменения – останавливайся, не форсируй.

```bash
git log --oneline -5
```
Последние пять коммитов. Проверить, что приехало то, что ожидалось.

```bash
git status -sb
```
Что изменено локально и не совпадает с репозиторием. В норме – пусто.

**Полный цикл деплоя:**
```bash
cd /home/nikita/agropipe
git pull
.venv/bin/python template/CHECK_executor.py
.venv/bin/python template/CHECK_artifacts.py
sudo systemctl restart agropipe-bot
sudo systemctl restart agropipe-dashboard
```

---

## 6. Проверки

```bash
.venv/bin/python template/CHECK_executor.py
```
Ни в одном документе не может появиться постороннее юрлицо.

```bash
.venv/bin/python template/CHECK_artifacts.py
```
Машинные идентификаторы (`obs_01`, `extraction`, `memory`) не утекают в клиентский текст.

```bash
.venv/bin/python CHECK_outbound.py
```
Исходящий пакет для второго сервера не содержит данных хозяйства.

```bash
.venv/bin/python CHECK_photo_exif.py
```
В кадрах не осталось EXIF-метаданных.

```bash
.venv/bin/python CHECK_dashboard.py
```
Панель не пишет в `cases/` и не отдаёт наружу лишнего.

```bash
.venv/bin/python CHECK_bot_draft.py
```
Сценарии бота: кнопки, переспрос, дедупликация, опрос о результате.

Все шесть подряд:
```bash
for f in template/CHECK_executor.py template/CHECK_artifacts.py CHECK_outbound.py \
         CHECK_photo_exif.py CHECK_dashboard.py CHECK_bot_draft.py; do
  echo "=== $f"; .venv/bin/python "$f" || echo "ПРОВАЛ: $f"
done
```
Строки с `!` – предупреждения, это нормально. Важно только `OK` или `FAIL` в конце
каждого блока.

---

## 7. Кейсы

```bash
ls -lt cases/ | head -10
```
Свежие кейсы сверху. Первое, что смотришь, когда пришла заявка.

```bash
ls -la cases/_draft/
```
Незавершённые черновики – материал пришёл, «Отправить» ещё не нажимали.
Папки, начинающиеся с подчёркивания (`_stale`, `_last_case`), – служебные, не люди.

```bash
ls -la cases/<id>/
```
Что внутри конкретного кейса. По набору файлов видно стадию:

| Файл | Значит |
|---|---|
| `intake.md`, `photos/` | кейс собран, разбор не начинался |
| `ANALYSIS_STARTED` | разбор идёт |
| `extraction.json`, `score.json` | первый проход и скоринг сделаны |
| `reasoning.json`, `case.json` | второй проход и сборка сделаны |
| `*.pdf` | документ отрендерен |
| `APPROVED` | одобрен к отправке |
| `SENT` | доставлен клиенту |
| `STUCK` | доставка сдалась после 5 попыток |
| `NEEDS_REVIEW` | требует твоего просмотра, автоматом не уйдёт |
| `outcome.json` | клиент сообщил результат |
| `delivery_attempts.json` | доставка пробовала и не смогла |

```bash
cat cases/<id>/intake.md
```
Что заявил клиент: культура, регион, хозяйство, комментарий.

```bash
touch cases/<id>/APPROVED
```
Одобрить к отправке вручную. Фоновый цикл подхватит в течение 45 секунд.
То же самое делает кнопка в боте.

```bash
rm -f cases/<id>/delivery_attempts.json cases/<id>/STUCK
```
Вернуть застрявший кейс в очередь доставки. Счётчик попыток обнулится.

---

## 8. Резервное копирование

```bash
.venv/bin/python backup_cases.py
```
Снять снапшот вручную. Делай перед любой опасной операцией с `cases/`.

```bash
.venv/bin/python verify_backup.py --name local
.venv/bin/python verify_backup.py --name server
```
Проверить, что последний снапшот целый и разворачивается. Имена назначений – из
`backup_config.yaml`.

```bash
ls -lt ~/backups/agropipe_cases/ | head
```
Список снапшотов, свежие сверху.

---

## 9. Состояние системы

```bash
df -h /
```
Свободное место. Кейсы с фотографиями его едят.

```bash
free -h
```
Оперативная память.

```bash
ss -tlnp | grep -E "8000|8080"
```
Кто слушает порты. Бот должен быть на `127.0.0.1:8000`, панель на `127.0.0.1:8080`.
Если вместо `127.0.0.1` увидишь `0.0.0.0` – сервис торчит наружу, это плохо.

```bash
uptime
```
Сколько сервер работает без перезагрузки.

---

## 10. Если что-то сломалось

**Бот не отвечает:**
```bash
sudo systemctl status agropipe-bot --no-pager | head -10
sudo journalctl -u agropipe-bot --since "1 hour ago" --no-pager | tail -40
curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```
Третья команда: любой код ответа (404 в том числе) означает, что процесс жив и слушает.
`Connection refused` – не слушает.

**Заключение не доставляется:**
```bash
cat cases/<id>/delivery_attempts.json
grep -A12 "delivery_error" webhook.log | tail -15
```

**Панель не открывается:**
Сначала проверь, жив ли туннель на маке – окно терминала с `ssh -L` должно быть открыто.
Потом:
```bash
sudo systemctl status agropipe-dashboard --no-pager | head -5
```

**Команда не находит модуль:**
Почти всегда – запустил голым `python3` вместо `.venv/bin/python`.

**`fatal: not a git repository`:**
Забыл `cd /home/nikita/agropipe`.

---

## 11. Опасное

Эти команды удаляют данные. Перед каждой – снапшот (`backup_cases.py`).

```bash
sudo systemctl stop agropipe-bot
ls -la cases/          # посмотреть, что удаляешь
rm -rf cases/*         # снести все кейсы и черновики
sudo systemctl start agropipe-bot
```
Полная чистка. Бота останавливать обязательно, иначе он допишет в удаляемые папки.

```bash
mv cases/<id> ~/removed_<id>_$(date +%Y%m%d)
```
Убрать один кейс, не удаляя. Безопаснее, чем `rm`, и обратимо.

Что **не** делать: `rm` внутри `~/backups/`, редактирование файлов кейса, уже
отправленного клиенту, любые `mv`/`rm` в `cases/` без предварительного `ls`.
