#!/usr/bin/env bash
# Деплой: подтянуть код, пересобрать образы, поднять и проверить.
#
# Использование:
#   ./deploy/deploy.sh              # только маркетплейс
#   ./deploy/deploy.sh bot-second   # ещё и второй бот
set -euo pipefail

cd "$(dirname "$0")/.."
SERVICES=("bot-market" "$@")

echo "== git pull"
git pull --ff-only

echo "== сборка: ${SERVICES[*]}"
docker compose -f deploy/docker-compose.yml build "${SERVICES[@]}"

echo "== запуск"
docker compose -f deploy/docker-compose.yml up -d --remove-orphans

echo "== проверка контейнеров"
docker compose -f deploy/docker-compose.yml ps

# Ждём, пока бот ответит на / (healthcheck внутри контейнера)
for attempt in $(seq 1 30); do
    if docker compose -f deploy/docker-compose.yml exec -T bot-market \
        curl -fsS http://127.0.0.1:8080/ >/dev/null 2>&1; then
        echo "== бот отвечает"
        break
    fi
    if [ "$attempt" -eq 30 ]; then
        echo "ОШИБКА: бот не ответил за 60 секунд" >&2
        docker compose -f deploy/docker-compose.yml logs --tail=50 bot-market >&2
        exit 1
    fi
    sleep 2
done

# Наружная проверка через nginx: адрес и метка сборки
DOMAIN="$(grep -E '^MINIAPP_DOMAIN=' .env | cut -d= -f2- || true)"
if [ -n "${DOMAIN:-}" ]; then
    echo "== наружная проверка https://$DOMAIN/api/miniapp/build"
    curl -fsS --max-time 15 "https://$DOMAIN/api/miniapp/build" || {
        echo "ПРЕДУПРЕЖДЕНИЕ: снаружи не отвечает — смотрите nginx и сертификат" >&2
    }
fi

echo "== готово"
