# Воспроизводимость deployment и rollback

## Фактический способ обновления

Server A является обычным git checkout `/home/nikita/agropipe` на branch `main`. Reflog показывает последовательные `git pull` и `git pull origin main`. Release package, immutable image, deployment manifest и release tag отсутствуют. После pull services перезапускаются вручную через systemd по RUNBOOK.

Фактический production commit: `1647df2897d31247f9a3d0ace123c7620923bc19`. Локальный audited commit до этой документации: `8a6f3e73b490a7214f878bde968fa12aaf9f9932`. Production отставал на семь commits, включая P0.6. В рамках P0.7A server не обновлялся, Server B не разворачивался.

## Что уже воспроизводимо из repo

- Python dependencies зафиксированы exact versions в `requirements.txt`.
- `setup.sh` создаёт `.venv`, проверяет native WeasyPrint libraries, ffmpeg и fonts.
- `pip check` на Server A: broken requirements не найдено.
- Установлены ffmpeg 8.0.1, nginx 1.28.3, certbot 4.0.0, rsync 3.4.1, Poppler tools и нужные Pango, HarfBuzz, Cairo, GDK Pixbuf, ffi и fontconfig packages.
- Bot и dashboard unit files находятся в `deploy` и побайтно совпадают с установленными copies.
- `deploy/agropipe-bot.logrotate` описывает правильную rotation policy.
- RUNBOOK описывает hourly cron и ручную проверку restore.

## Что остаётся ручным или находится вне repo

1. Создание user `nikita`, его groups и SSH authorized key.
2. Git deploy key `/home/nikita/.ssh/repo` и SSH config.
3. `.env` с MAX credentials и owner ID.
4. Установка systemd units, daemon reload и enable.
5. Фактический nginx vhost в `/etc/nginx/sites-available/default`.
6. Certbot issuance и содержимое `/etc/letsencrypt`.
7. Trust store для MAX TLS и история установки Russian Trusted Root CA.
8. User crontab для hourly backup.
9. Создание `/home/nikita/backups/agropipe_cases` и ownership.
10. Firewall и cloud security group.
11. Zabbix agent и его monitoring source list.
12. Установка logrotate policy. Она описана в repo, но фактически отсутствует в `/etc/logrotate.d`.
13. `backup_config.yaml`. На Server A его нет, поэтому second destination не существует.

Следствие: repo plus docs достаточно для восстановления application files, но недостаточно для идентичного production host без ручной инвентаризации этого документа.

## Clean source probe

Реальный production checkout не переключался. Через `git archive` были распакованы две disposable copies:

- previous known good first parent `443bfb85681bb3ac7f7467b25059556eab664dd9`;
- current production `1647df2897d31247f9a3d0ace123c7620923bc19`.

Обе copies были импортированы отдельным Python process с synthetic token. `GET /webhook` через in process ASGI boundary вернул `200` и `ok=true`. Exit code обеих probes равен 0. Это подтверждает source level rollback startup, но не заменяет production service restart и traffic test.

## Проверенный rollback scope

Проверено на disposable copies:

1. Извлечение previous commit из имеющегося git object store.
2. Import приложения и health route previous commit.
3. Извлечение current production commit.
4. Import приложения и health route current commit.

Не выполнялось на production:

- переключение working tree;
- downgrade `.venv` dependencies;
- systemd restart после checkout;
- real webhook traffic на previous commit;
- forward migration state schema.

Причина – на Server A находился реальный draft, а доказанной необходимости рисковать production checkout не было.

## Production rollback procedure

Перед выполнением нужен maintenance window и root operator.

1. Проверить dashboard, active markers, webhook activity и отсутствие uninterruptible client job.
2. Зафиксировать `git rev-parse HEAD` и `git status`.
3. Создать backup командой `.venv/bin/python backup_cases.py`.
4. Проверить backup командой `.venv/bin/python verify_backup.py`.
5. Не удалять четыре untracked certificate artifacts и любые real cases.
6. Переключить checkout на exact known good commit через `git checkout <commit>`.
7. Если `requirements.txt` изменился, синхронизировать `.venv` по exact file до запуска.
8. Выполнить `sudo systemctl restart agropipe-bot.service` и затем dashboard при необходимости.
9. Проверить loopback `/health`, public `/health`, единственный bot PID, dashboard и state hash.
10. При возврате вперёд выполнить `git checkout main`, получить approved commit, снова синхронизировать dependencies и повторить restart plus health checks.

Нельзя использовать clean или reset, пока в working tree находятся manual runtime artifacts. Желательно перейти на immutable releases с отдельным `current` symlink и сохранением минимум двух releases.

## Reboot readiness

Bot, dashboard, nginx, cron, Zabbix и certbot timer имеют enabled state. Root filesystem и `/boot` обычные ext4 mounts; отдельного `cases` mount нет. Это положительные предпосылки, но reboot получил `NOT TESTED`.

Для будущего scheduled reboot:

1. Подтвердить отсутствие active case delivery и свежесть off host backup.
2. Зафиксировать cases hash, service PIDs, enabled state и network ports.
3. Иметь provider console или out of band доступ на случай потери SSH.
4. Выполнить reboot от root.
5. После появления SSH проверить mounts, chrony, bot, dashboard, nginx, cron, certbot, Zabbix, public health, state hash и отсутствие duplicate processes.
6. Зафиксировать total recovery time и любой период 502.

## Рекомендуемая целевая поставка

- Версионированный release manifest с git commit, requirements hash, system packages и config schema.
- Idempotent bootstrap для user, directories, permissions, systemd, nginx, logrotate, backup destination и health checks.
- Secrets provisioning отдельно от git.
- Preflight, deploy, verify и rollback как одна operator procedure.
- Off host backup restore check до переключения release.
- Запрет deploy при dirty tracked working tree или active delivery marker.
