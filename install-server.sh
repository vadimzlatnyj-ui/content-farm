#!/usr/bin/env bash
# Контент-ферма на сервере (VPS с Ubuntu/Debian) — установка и обновление одной командой:
#   curl -fsSL https://raw.githubusercontent.com/vadimzlatnyj-ui/content-farm/main/install-server.sh | sudo bash
# Повторный запуск той же команды обновляет ферму до последней версии (настройки, ключи и ролики остаются).
set -euo pipefail

REPO="https://github.com/vadimzlatnyj-ui/content-farm"
DIR="${FARM_DIR:-/opt/content-farm}"
PORT="${FARM_PORT:-8000}"

say() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
  echo "Запусти от root: добавь sudo перед bash (… | sudo bash)"; exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  say "Ставлю Docker (один раз, пара минут)…"
  curl -fsSL https://get.docker.com | sh
fi
if ! command -v git >/dev/null 2>&1; then
  say "Ставлю git…"
  apt-get update -qq && apt-get install -y -qq git
fi

if [ -d "$DIR/.git" ]; then
  say "Обновляю ферму в $DIR…"
  git -C "$DIR" fetch --depth 1 origin main
  git -C "$DIR" reset --hard origin/main
else
  say "Скачиваю ферму в $DIR…"
  git clone --depth 1 "$REPO" "$DIR"
fi
cd "$DIR"

NEWPASS=""
if ! grep -qs '^PANEL_PASSWORD=..' .env; then
  PASS=""
  if (exec < /dev/tty) 2>/dev/null; then  # есть терминал — спрашиваем
    read -r -p "Придумай пароль панели (Enter — придумать за тебя): " PASS < /dev/tty || true
  fi
  if [ "${#PASS}" -lt 6 ]; then
    PASS="$(head -c 200 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | cut -c1-14)"
  fi
  printf 'PANEL_PASSWORD=%s\n' "$PASS" > .env
  chmod 600 .env
  NEWPASS="$PASS"
fi

say "Собираю и запускаю (первый раз 5–10 минут)…"
docker compose up -d --build

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT"/tcp >/dev/null || true
fi

IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
say "Готово! Панель: http://$IP:$PORT"
if [ -n "$NEWPASS" ]; then
  echo "Пароль панели: $NEWPASS   (запиши его; поменять — в файле $DIR/.env, затем снова эта команда)"
else
  echo "Пароль панели — прежний (в файле $DIR/.env)."
fi
echo "Ролики и настройки лежат в $DIR/farm-data. Обновить ферму — снова эта же команда."
echo "Лог: cd $DIR && docker compose logs -f --tail 100"
