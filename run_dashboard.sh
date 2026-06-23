#!/usr/bin/env bash
# Запуск дашборда + публичная ссылка для друзей.
#
#   ./run_dashboard.sh         — сервер на всех интерфейсах (LAN) + туннель в интернет
#   ./run_dashboard.sh lan     — только LAN (без туннеля)
#
# Требования: PostgreSQL запущен, зависимости установлены (.venv), cloudflared установлен
# (brew install cloudflared) — для публичной ссылки.

set -e
cd "$(dirname "$0")"
PORT=8765
PY=.venv/bin/streamlit
[ -x "$PY" ] || PY=streamlit

echo "▶ Запускаю PostgreSQL (если не запущен)…"
pg_ctl -D /opt/homebrew/var/postgresql@16 status >/dev/null 2>&1 || \
  pg_ctl -D /opt/homebrew/var/postgresql@16 -l /tmp/pg16.log start >/dev/null 2>&1 || true

echo "▶ Запускаю Streamlit на 0.0.0.0:$PORT…"
pkill -f "streamlit run" 2>/dev/null || true
sleep 1
# Сетевые настройки задаём ФЛАГАМИ (а не в config.toml, чтобы не сломать облачный деплой)
nohup "$PY" run dashboard/app.py \
  --server.address 0.0.0.0 --server.port "$PORT" --server.headless true \
  --server.enableCORS false --server.enableXsrfProtection false \
  > /tmp/streamlit.log 2>&1 &
sleep 5

LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo "<ваш-ip>")
echo ""
echo "✅ Локально:        http://localhost:$PORT"
echo "✅ В той же сети:   http://$LAN_IP:$PORT   (для друзей по тому же Wi-Fi)"

if [ "$1" = "lan" ]; then
  echo "ℹ Туннель пропущен (режим lan)."; exit 0
fi

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "⚠ cloudflared не установлен — публичной ссылки не будет. Установка: brew install cloudflared"
  exit 0
fi

echo "▶ Поднимаю публичный туннель (cloudflared)…"
pkill -f "cloudflared tunnel" 2>/dev/null || true
sleep 1
nohup cloudflared tunnel --url "http://localhost:$PORT" --protocol http2 > /tmp/cloudflared.log 2>&1 &
for i in $(seq 1 25); do
  sleep 2
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' /tmp/cloudflared.log | head -1)
  [ -n "$URL" ] && break
done
echo ""
if [ -n "$URL" ]; then
  echo "🌍 Публичная ссылка (шлите друзьям): $URL"
  echo "   (работает, пока запущены этот ноутбук, Streamlit и туннель)"
else
  echo "⚠ Не удалось получить ссылку — смотрите /tmp/cloudflared.log"
fi
