#!/usr/bin/env bash
set -euo pipefail
# errtrace: ловушка ERR транзакции срабатывает и при сбое внутри функции
# (set_expected_release). Она же наследуется в $(...) и ( ) – там обработчик
# только выходит с ошибкой, откат делает основной процесс (блок ERR-HANDLER).
set -o errtrace

# Код выхода «откат не дошёл до конца»: отличается от отказа до изменений (1),
# ошибки вызова (2) и кодов systemctl. Записан в deploy/server-b/README.md.
ROLLBACK_INCOMPLETE_STATUS=70

usage() {
  echo "Usage: $0 --archive FILE --manifest FILE --expected-commit SHA [--activate]" >&2
}

archive=""
manifest=""
expected_commit=""
activate=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --archive) archive="$2"; shift 2 ;;
    --manifest) manifest="$2"; shift 2 ;;
    --expected-commit) expected_commit="$2"; shift 2 ;;
    --activate) activate=1; shift ;;
    *) usage; exit 2 ;;
  esac
done

# AGROPIPE_B_INSTALL_ROOT – только для тестов: весь /opt и /etc скрипта
# уходит внутрь этого каталога. Под root переменная запрещена ($EUID из
# окружения не подменяется), без неё скрипт, как прежде, требует root.
# Отказ под root проверяется отдельным тестом (tests/test_install_release.py).
# ==== ROOT-GUARD BEGIN – НЕ ТРОГАТЬ МЕТКУ: тест вырезает и исполняет блок ====
install_root="${AGROPIPE_B_INSTALL_ROOT:-}"
if [ -n "$install_root" ]; then
  if [ "$EUID" -eq 0 ]; then
    echo "AGROPIPE_B_INSTALL_ROOT is test-only and is refused for root." >&2
    exit 2
  fi
  case "$install_root" in
    /*) ;;
    *) echo "AGROPIPE_B_INSTALL_ROOT must be an absolute path." >&2; exit 2 ;;
  esac
  if [ "$install_root" = "/" ] || [ ! -d "$install_root" ] || [ -L "$install_root" ]; then
    echo "AGROPIPE_B_INSTALL_ROOT must be an existing directory other than /." >&2
    exit 2
  fi
elif [ "$EUID" -ne 0 ]; then
  usage
  exit 2
fi
# ==== ROOT-GUARD END – НЕ ТРОГАТЬ МЕТКУ ====
if [ ! -f "$archive" ] || [ ! -f "$manifest" ]; then
  usage
  exit 2
fi
server_b_root="$install_root/opt/agropipe/server-b"
config_root="$install_root/etc/agropipe/server-b"
unit_root="$install_root/etc/systemd/system"
rollback_root="$install_root/var/lib/agropipe/server-b/rollback"
case "$expected_commit" in
  *[!0-9a-f]*|'') echo "Expected commit must be a full lowercase SHA." >&2; exit 2 ;;
esac
if [ "${#expected_commit}" -ne 40 ]; then
  echo "Expected commit must be a full lowercase SHA." >&2
  exit 2
fi

# Копии от неполного отката (код 70) любого SHA блокируют любую установку и
# активацию: хост в смешанном состоянии, пока человек его не починит.
if [ -d "$rollback_root" ] && [ -n "$(ls -A "$rollback_root")" ]; then
  echo "Rollback copies left by an incomplete rollback are kept in $rollback_root: $(ls -A "$rollback_root" | tr '\n' ' ')" >&2
  echo "Repair the host by hand using these copies (deploy/server-b/README.md, exit code 70), then remove $rollback_root before installing or activating any release." >&2
  exit 1
fi

# The legacy release transaction does not update routed catalog digests/env.
# Refuse before any filesystem/service mutation; route switch is independent.
if [ "$activate" -eq 1 ] && { systemctl is-active --quiet agropipe-server-b-routes.socket || systemctl is-enabled --quiet agropipe-server-b-routes.socket || systemctl is-active --quiet agropipe-server-b-routes.service; }; then
  echo "Routed runtime requires a coordinated compatible release plan." >&2
  exit 1
fi

# Установка без --activate только распаковывает релиз и готовит его окружения;
# current, SHA, юниты и службы меняет только --activate. releases/<sha> никогда
# не перезаписывается: повторная распаковка того же SHA сверяет манифест
# (release_tool.py install) и при совпадении ничего не делает, при расхождении
# – отказ.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
release_root="$server_b_root/releases"
release="$release_root/$expected_commit"
release_existed=0
if [ -e "$release" ] || [ -L "$release" ]; then
  release_existed=1
fi
python3 "$script_dir/release_tool.py" install \
  --archive "$archive" \
  --manifest "$manifest" \
  --expected-commit "$expected_commit" \
  --release-root "$release_root"

# Профили owner-test выводятся правилом из юнитов релиза, а не перечнем:
# agropipe-server-b-<имя>-test.socket -> <имя>-test.env, <имя>-eval.env,
# .venv-<имя>, requirements-server-b-<имя>.txt. Установлен профиль, у которого
# есть <имя>-test.env; неустановленные транзакция не строит и не ставит, но
# их сокеты проверяет. Порт у профилей общий, поэтому включён может быть только
# один, и после активации включается тот же, что был до неё, или ни одного.
all_profiles=""
profiles=""
for socket_path in "$release"/deploy/server-b/agropipe-server-b-*-test.socket; do
  [ -f "$socket_path" ] || continue
  name="${socket_path##*/agropipe-server-b-}"
  name="${name%-test.socket}"
  case "$name" in
    ''|*[!a-z0-9]*) echo "Unexpected owner-test unit name: $socket_path" >&2; exit 1 ;;
  esac
  all_profiles="$all_profiles $name"
  if [ -f "$config_root/$name-test.env" ]; then
    profiles="$profiles $name"
  fi
done

enabled_profile=""
if [ "$activate" -eq 1 ]; then
  # Профиль включён, если его сокет enabled или active. Смешанное состояние –
  # поломка; включённый сокет без <имя>-test.env транзакция вернуть не может.
  # Все отказы – до первого изменяющего вызова.
  on_sockets=""
  on_count=0
  for name in $all_profiles; do
    socket="agropipe-server-b-$name-test.socket"
    socket_enabled=no
    socket_active=no
    if systemctl is-enabled --quiet "$socket"; then socket_enabled=yes; fi
    if systemctl is-active --quiet "$socket"; then socket_active=yes; fi
    if [ "$socket_enabled" = no ] && [ "$socket_active" = no ]; then
      continue
    fi
    if [ "$socket_enabled" != "$socket_active" ]; then
      echo "Owner-test socket $socket is in a mixed state (enabled=$socket_enabled, active=$socket_active); make it both enabled and active or neither before activation." >&2
      exit 1
    fi
    if [ ! -f "$config_root/$name-test.env" ]; then
      echo "Owner-test socket $socket is enabled or active (enabled=$socket_enabled, active=$socket_active) but profile $name is not installed: $config_root/$name-test.env is missing; the release transaction cannot restore it." >&2
      exit 1
    fi
    on_sockets="$on_sockets $socket (enabled=$socket_enabled, active=$socket_active);"
    on_count=$((on_count + 1))
    enabled_profile="$name"
  done
  if [ "$on_count" -gt 1 ]; then
    echo "Owner-test sockets share one port, but more than one is enabled or active:$on_sockets leave exactly one before activation." >&2
    exit 1
  fi
  echo "до активации: ${enabled_profile:-ни одного}"
  # Ключ нужен только профилю, который будет включён обратно.
  if [ -n "$enabled_profile" ]; then
    credential="$config_root/$enabled_profile-eval.env"
    if [ ! -f "$credential" ] || [ -L "$credential" ]; then
      echo "Enabled owner-test profile $enabled_profile has no credential file: $credential" >&2
      exit 1
    fi
  fi
fi

build_runtime() {
  local venv="$1"
  local requirements="$2"
  local freeze="$3"
  if [ ! -x "$venv/bin/python" ]; then
    python3 -m venv "$venv"
  fi
  "$venv/bin/python" -m pip install --disable-pip-version-check \
    --requirement "$requirements"
  "$venv/bin/python" -m pip check
  "$venv/bin/python" -m pip freeze > "$freeze"
}

# Уже распакованный релиз не пересобирается: окружения только проверяются.
# Для окружения профиля owner-test, установленного после распаковки, отказ
# даёт готовые команды: удалить релиз (только если он не текущий) и распаковать
# его заново – тогда окружение профиля соберётся.
verify_runtime() {
  local venv="$1"
  local profile="${2:-}"
  if [ ! -x "$venv/bin/python" ]; then
    if [ -n "$profile" ]; then
      echo "Owner-test profile $profile is installed ($config_root/$profile-test.env), but release $expected_commit was unpacked before it: $venv is missing. --activate never builds runtimes of an unpacked release." >&2
      echo "Remove the release (refused while it is current) and unpack it again, then repeat the activation:" >&2
      echo "  sudo sh -c 'test \"\$(readlink -f $server_b_root/current)\" != \"$release\" && rm -rf \"$release\"'" >&2
      echo "  sudo \"$script_dir/install_release.sh\" --archive \"$archive\" --manifest \"$manifest\" --expected-commit $expected_commit" >&2
    else
      echo "Release $expected_commit is already unpacked, but $venv is missing; an unpacked release is never rebuilt in place." >&2
    fi
    exit 1
  fi
  if ! "$venv/bin/python" -m pip check; then
    echo "pip check failed for $venv in the already unpacked release $expected_commit." >&2
    exit 1
  fi
}

if [ "$release_existed" -eq 0 ]; then
  build_runtime "$release/.venv" \
    "$release/requirements-server-b.txt" "$release/installed-freeze.txt"
  # Окружение каждого установленного профиля – часть готового релиза: релиз не
  # становится текущим, пока окружение с ключом отсутствует или несогласованно.
  for name in $profiles; do
    build_runtime "$release/.venv-$name" \
      "$release/requirements-server-b-$name.txt" "$release/installed-freeze-$name.txt"
  done
  chown -R root:root "$release"
  find "$release" -type d -exec chmod go-w {} +
  find "$release" -type f -exec chmod go-w {} +
  # The unprivileged service validates this root-owned public provenance file.
  # secure-transfer may have supplied it as 0600, so normalize explicitly.
  chmod 0644 "$release/release-manifest.json"
else
  verify_runtime "$release/.venv"
  for name in $profiles; do
    verify_runtime "$release/.venv-$name" "$name"
  done
fi

if [ "$activate" -eq 0 ]; then
  if [ "$release_existed" -eq 1 ]; then
    echo "Server B release $expected_commit is already unpacked and matches its manifest; nothing changed."
  else
    echo "Unpacked Server B release $expected_commit into $release; not activated: current, expected SHAs, units and services are unchanged."
  fi
  exit 0
fi

set_expected_release() {
  local path="$1"
  local sha="$2"
  python3 - "$path" "$sha" <<'PY'
import os
import stat
import sys
import tempfile

path, sha = sys.argv[1:]
st = os.stat(path)
with open(path, encoding="utf-8") as stream:
    lines = stream.read().splitlines()
matches = [i for i, line in enumerate(lines) if line.startswith("AGROPIPE_B_EXPECTED_RELEASE_SHA=")]
if len(matches) != 1:
    raise SystemExit(f"{path}: expected exactly one AGROPIPE_B_EXPECTED_RELEASE_SHA")
lines[matches[0]] = "AGROPIPE_B_EXPECTED_RELEASE_SHA=" + sha
directory = os.path.dirname(path)
fd, temporary = tempfile.mkstemp(prefix=".expected-release-", dir=directory, text=True)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, stat.S_IMODE(st.st_mode))
    os.chown(temporary, st.st_uid, st.st_gid)
    os.replace(temporary, path)
    directory_fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY
}

env_files="server-b.env"
units="agropipe-server-b.service"
for name in $profiles; do
  env_files="$env_files $name-test.env"
  units="$units agropipe-server-b-$name-test.service agropipe-server-b-$name-test.socket"
done
# readlink -f из GNU coreutils печатает путь и для несуществующей ссылки
# (достаточно, чтобы существовал каталог), поэтому сначала проверяется сама
# ссылка: на чистом хосте прежнего релиза нет.
previous_release=""
if [ -L "$server_b_root/current" ] || [ -e "$server_b_root/current" ]; then
  previous_release="$(readlink -f "$server_b_root/current")"
fi
# Прежнее состояние основной службы: откат первой активации не запускает и не
# оставляет включённой службу, которой до неё не было.
main_was_enabled=no
main_was_active=no
if systemctl is-enabled --quiet agropipe-server-b.service; then main_was_enabled=yes; fi
if systemctl is-active --quiet agropipe-server-b.service; then main_was_active=yes; fi
previous_shas=""
for env_file in $env_files; do
  sha="$(sed -n 's/^AGROPIPE_B_EXPECTED_RELEASE_SHA=//p' "$config_root/$env_file" 2>/dev/null || true)"
  previous_shas="$previous_shas $env_file=$sha"
done
# Прежние файлы юнитов сохраняются до установки новых: откат возвращает их
# побайтно, а юнит, которого раньше не было, удаляет. Копии лежат в постоянном
# месте, не во временном каталоге: при неполном откате (код 70) они нужны для
# ручного ремонта и должны пережить перезагрузку. Оставшиеся копии любого SHA
# останавливают скрипт в самом начале.
units_backup="$rollback_root/$expected_commit"
mkdir -p "$rollback_root"
chmod 0700 "$rollback_root"
mkdir -m 0700 "$units_backup"
switched=0

# Откат пробует каждый шаг (set +e), даже если предыдущий упал: недошедший
# до конца откат хуже, чем откат с названными упавшими шагами. daemon-reload
# выполняется всегда. Если хоть один шаг упал – строка ROLLBACK INCOMPLETE и
# код ROLLBACK_INCOMPLETE_STATUS; иначе – код исходного сбоя.
rollback_failed_steps=""
rollback_step() {
  local step_status="$1"
  local step="$2"
  if [ "$step_status" -ne 0 ]; then
    echo "rollback step failed: $step (exit $step_status)" >&2
    rollback_failed_steps="$rollback_failed_steps $step"
  fi
}

rollback_activation() {
  local status="$1"
  local step_status
  local unit_failed=0
  set +e
  if [ "$switched" -eq 1 ] && [ -n "$previous_release" ]; then
    ln -sfn "$previous_release" "$next_link"
    step_status=$?
    if [ "$step_status" -eq 0 ]; then
      mv -Tf "$next_link" "$server_b_root/current"
      step_status=$?
    fi
    rollback_step "$step_status" restore-current
  elif [ "$switched" -eq 1 ]; then
    rm -f "$server_b_root/current"
    rollback_step $? remove-current
  fi
  for entry in $previous_shas; do
    if [ -n "${entry#*=}" ]; then
      set_expected_release "$config_root/${entry%%=*}" "${entry#*=}"
      rollback_step $? "restore-sha:${entry%%=*}"
    fi
  done
  # Служба, которой до активации не было запущено или включено, останавливается
  # и выключается до того, как её юнит будет возвращён или удалён.
  if [ "$main_was_active" = no ]; then
    systemctl stop agropipe-server-b.service
    rollback_step $? stop-default-service
  fi
  if [ "$main_was_enabled" = no ]; then
    systemctl disable agropipe-server-b.service
    rollback_step $? disable-default-service
  fi
  for unit in $units; do
    if [ -f "$units_backup/$unit" ]; then
      cp -p "$units_backup/$unit" "$unit_root/$unit"
      step_status=$?
      rollback_step "$step_status" "restore-unit:$unit"
    else
      rm -f "$unit_root/$unit"
      step_status=$?
      rollback_step "$step_status" "remove-unit:$unit"
    fi
    [ "$step_status" -eq 0 ] || unit_failed=1
  done
  if [ "$unit_failed" -eq 0 ]; then
    rm -rf "$units_backup"
  else
    echo "Previous unit files are kept in $units_backup" >&2
  fi
  systemctl daemon-reload
  rollback_step $? daemon-reload
  if [ "$main_was_active" = yes ]; then
    systemctl restart agropipe-server-b.service
    rollback_step $? restart-default-service
  fi
  # Активация никогда не выключает сокет owner-test (это заперто тестом),
  # поэтому включать обратно нечего: достаточно вернуть службу в простой.
  if [ -n "$enabled_profile" ]; then
    systemctl stop "agropipe-server-b-$enabled_profile-test.service"
    rollback_step $? stop-owner-test-service
  fi
  if [ -n "$rollback_failed_steps" ]; then
    echo "ROLLBACK INCOMPLETE:$rollback_failed_steps" >&2
    # Прежнее состояние – для ручного ремонта по deploy/server-b/README.md.
    echo "previous current: ${previous_release:-none}" >&2
    echo "previous expected SHAs:$previous_shas" >&2
    echo "default service before activation: enabled=$main_was_enabled active=$main_was_active" >&2
    exit "$ROLLBACK_INCOMPLETE_STATUS"
  fi
  exit "$status"
}

# ==== ERR-HANDLER BEGIN – НЕ ТРОГАТЬ МЕТКУ: тест вырезает и исполняет блок ====
on_transaction_error() {
  local status="$?"
  # errtrace наследует ловушку в $(...) и ( ): там только выход с ошибкой,
  # откат выполнит основной процесс, получив сбой подстановки. Проверка через
  # BASH_SUBSHELL, а не BASHPID: второго нет в bash 3.2.
  if [ "$BASH_SUBSHELL" -ne 0 ]; then
    exit "$status"
  fi
  trap - ERR
  rollback_activation "$status"
}
# ==== ERR-HANDLER END – НЕ ТРОГАТЬ МЕТКУ ====

next_link="$server_b_root/current.next"
trap on_transaction_error ERR
for unit in $units; do
  if [ -f "$unit_root/$unit" ]; then
    cp -p "$unit_root/$unit" "$units_backup/$unit"
  fi
done
for unit in $units; do
  install -o root -g root -m 0644 \
    "$release/deploy/server-b/$unit" "$unit_root/$unit"
done
for env_file in $env_files; do
  set_expected_release "$config_root/$env_file" "$expected_commit"
done
ln -sfn "releases/$expected_commit" "$next_link"
mv -Tf "$next_link" "$server_b_root/current"
switched=1
systemctl daemon-reload

systemctl enable agropipe-server-b.service
systemctl restart agropipe-server-b.service
systemctl is-active --quiet agropipe-server-b.service
if [ -n "$enabled_profile" ]; then
  socket="agropipe-server-b-$enabled_profile-test.socket"
  service="agropipe-server-b-$enabled_profile-test.service"
  systemctl disable --now "$service" >/dev/null 2>&1 || true
  systemctl enable --now "$socket"
  systemctl is-active --quiet "$socket"
  # Start once without a provider request. ExecStartPre validates the exact
  # release/profile; then return the credential-bearing service to idle.
  systemctl start "$service"
  systemctl is-active --quiet "$service"
  systemctl stop "$service"
  systemctl is-active --quiet "$socket"
  if systemctl is-active --quiet "$service"; then
    echo "Scoped credential-bearing service must be idle after activation." >&2
    false
  fi
  echo "Owner-test profile $enabled_profile re-enabled for $expected_commit."
else
  echo "No owner-test profile was enabled before activation; none is enabled now."
fi
trap - ERR
rm -rf "$units_backup"

echo "Installed and activated Server B release $expected_commit"
