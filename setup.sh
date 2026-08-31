#!/usr/bin/env bash
# Первичная настройка. Запускать из корня AUTOMATIZATION:  bash setup.sh
set -e

OS="$(uname -s)"

echo "==> Виртуальное окружение (.venv)"
PYBIN=""
for cand in $(compgen -c python3 | grep -E '^python3(\.[0-9]+)?$' | sort -u); do
  if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
    PYBIN="$cand"
    break
  fi
done
if [ -z "$PYBIN" ]; then
  echo "Нужен Python 3.10 или новее в PATH." >&2
  echo "Системный /usr/bin/python3 старых версий для рендера не годится:" >&2
  echo "WeasyPrint падает на импорте." >&2
  if [ "$OS" = "Darwin" ]; then
    echo "Поставьте:  brew install python@3.12" >&2
  else
    echo "Поставьте:  sudo apt update && sudo apt install -y python3 python3-venv python3-dev" >&2
  fi
  exit 1
fi
echo "    интерпретатор: $PYBIN ($(command -v "$PYBIN"))"

if [ ! -d .venv ]; then
  if ! "$PYBIN" -m venv .venv 2>/tmp/venv_err.$$; then
    cat /tmp/venv_err.$$ >&2
    rm -f /tmp/venv_err.$$
    if [ "$OS" = "Linux" ]; then
      echo "На Debian/Ubuntu модуль venv часто выделен в отдельный пакет." >&2
      echo "Поставьте:  sudo apt install -y ${PYBIN}-venv" >&2
    fi
    exit 1
  fi
  rm -f /tmp/venv_err.$$
fi

echo "==> Системные библиотеки WeasyPrint"
if [ "$OS" = "Linux" ]; then
  REQUIRED_LIBS="libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libcairo2 libgdk-pixbuf-2.0-0 libffi-dev fontconfig build-essential python3-dev"
  MISSING=""
  for lib in $REQUIRED_LIBS; do
    dpkg -s "$lib" >/dev/null 2>&1 || MISSING="$MISSING $lib"
  done
  if [ -n "$MISSING" ]; then
    echo "    не хватает:$MISSING"
    if [ -t 0 ]; then
      read -r -p "    поставить через sudo apt install? [y/N] " ans
    else
      ans="n"
    fi
    if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
      sudo apt-get update && sudo apt-get install -y $MISSING
    else
      echo "    поставьте вручную:" >&2
      echo "        sudo apt-get install -y$MISSING" >&2
      exit 1
    fi
  else
    echo "    всё на месте"
  fi
else
  echo "    macOS: ожидаются библиотеки Homebrew (см. README/Brewfile при наличии)"
fi

echo "==> ffmpeg (конвертация голосовых MAX в mp3, intake.py)"
if command -v ffmpeg >/dev/null 2>&1; then
  echo "    найден: $(command -v ffmpeg)"
elif [ "$OS" = "Linux" ]; then
  if [ -t 0 ]; then
    read -r -p "    не найден, поставить через sudo apt install ffmpeg? [y/N] " ans
  else
    ans="n"
  fi
  if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
    sudo apt-get update && sudo apt-get install -y ffmpeg
  else
    echo "    поставьте вручную:  sudo apt-get install -y ffmpeg" >&2
    exit 1
  fi
else
  echo "    не найден. Поставьте:  brew install ffmpeg" >&2
  exit 1
fi

echo "==> Зависимости (requirements.txt)"
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

echo "==> Шрифты IBM Plex"
mkdir -p template/fonts
REQUIRED_FONTS=$(grep -hoE "fonts/[A-Za-z0-9_-]+\.woff" template/*.j2 | sort -u)
MISSING_FONTS=""
for f in $REQUIRED_FONTS; do
  fname="${f#fonts/}"
  [ -f "template/fonts/$fname" ] || MISSING_FONTS="$MISSING_FONTS $fname"
done

if [ -z "$MISSING_FONTS" ]; then
  echo "    уже на месте (пришли с git clone), пропускаю скачивание"
else
  echo "    не хватает:$MISSING_FONTS"
  if ! command -v npm >/dev/null 2>&1; then
    echo "npm не найден, а нужные .woff отсутствуют в template/fonts/." >&2
    echo "Возьмите их из репозитория (git clone) или установите npm и перезапустите setup.sh." >&2
    exit 1
  fi
  TMP=$(mktemp -d)
  (
    cd "$TMP"
    npm pack @ibm/plex-sans @ibm/plex-mono >/dev/null 2>&1
    for f in *.tgz; do tar xzf "$f"; mv package "${f%.tgz}"; done
  )
  SANS=$(find "$TMP" -path "*plex-sans*/fonts/complete/woff" -type d | head -1)
  MONO=$(find "$TMP" -path "*plex-mono*/fonts/complete/woff" -type d | head -1)
  for fname in $MISSING_FONTS; do
    case "$fname" in
      IBMPlexSans-*) cp "$SANS/$fname" template/fonts/ ;;
      IBMPlexMono-*) cp "$MONO/$fname" template/fonts/ ;;
    esac
  done
  rm -rf "$TMP"
fi
ls template/fonts/

echo "==> Структура"
mkdir -p cases refbook

echo "==> Проверка рендера"
.venv/bin/python template/render.py template/case_sample.json cases/_smoke

echo "==> Готово"
