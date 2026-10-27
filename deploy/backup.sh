#!/usr/bin/env bash
# Ежедневный бэкап: дамп базы + копия каталога certbot (чтобы не перевыпускать
# сертификаты при переезде). Храним 7 последних дампов.
#
# Использование (cron, каждый день в 3:30):
#   30 3 * * * cd /srv/bots && ./deploy/backup.sh >> /var/log/bots-backup.log 2>&1
#
# Куда складывать: по умолчанию /srv/backups (локально). Если задать OFFSITE_DIR,
# дамп копируется ещё и туда (например, смонтированный S3 через rclone).
set -euo pipefail

cd "$(dirname "$0")/.."

BACKUP_DIR="${BACKUP_DIR:-/srv/backups}"
OFFSITE_DIR="${OFFSITE_DIR:-}"
KEEP="${KEEP:-7}"
STAMP="$(date +%Y-%m-%d_%H-%M)"

mkdir -p "$BACKUP_DIR"

# 1. Дамп базы. Пароль берём из .env, чтобы не хранить его в cron.
POSTGRES_USER="$(grep -E '^POSTGRES_USER=' .env | cut -d= -f2- || echo bot)"
POSTGRES_DB="$(grep -E '^POSTGRES_DB=' .env | cut -d= -f2- || echo bot)"
POSTGRES_USER="${POSTGRES_USER:-bot}"
POSTGRES_DB="${POSTGRES_DB:-bot}"

docker compose -f deploy/docker-compose.yml exec -T postgres \
    pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --clean --if-exists \
    | gzip -9 > "$BACKUP_DIR/db-$STAMP.sql.gz"

# 2. MySQL — только если контейнер поднят (боты на Node.js, профиль mysql)
if docker compose -f deploy/docker-compose.yml ps mysql 2>/dev/null | grep -q "Up"; then
    MYSQL_ROOT_PASSWORD="$(grep -E '^MYSQL_ROOT_PASSWORD=' .env | cut -d= -f2-)"
    docker compose -f deploy/docker-compose.yml exec -T mysql \
        mysqldump --single-transaction --quick --routines -uroot -p"$MYSQL_ROOT_PASSWORD" \
        --all-databases 2>/dev/null | gzip -9 > "$BACKUP_DIR/mysql-$STAMP.sql.gz"
    echo "MySQL: mysqldump-$STAMP.sql.gz"
fi

# 3. Сертификаты и конфиги (маленькие, но восстанавливать их вручную больно)
tar czf "$BACKUP_DIR/certs-$STAMP.tar.gz" -C deploy certbot/conf 2>/dev/null || true

# 4. Офсайт-копия, если задана
if [ -n "$OFFSITE_DIR" ]; then
    mkdir -p "$OFFSITE_DIR"
    cp -f "$BACKUP_DIR"/db-*.sql.gz "$OFFSITE_DIR/" 2>/dev/null || true
    cp -f "$BACKUP_DIR"/mysql-*.sql.gz "$OFFSITE_DIR/" 2>/dev/null || true
    cp -f "$BACKUP_DIR/certs-$STAMP.tar.gz" "$OFFSITE_DIR/" 2>/dev/null || true
fi

# 5. Ротация: оставляем KEEP последних дампов
ls -1t "$BACKUP_DIR"/db-*.sql.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f
ls -1t "$BACKUP_DIR"/mysql-*.sql.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f
ls -1t "$BACKUP_DIR"/certs-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f

# 6. Проверка, что дамп не пустой
size="$(stat -c %s "$BACKUP_DIR/db-$STAMP.sql.gz")"
if [ "$size" -lt 1000 ]; then
    echo "ОШИБКА: дамп подозрительно маленький ($size байт)" >&2
    exit 1
fi

echo "OK $(date -Is): db-$STAMP.sql.gz ($size байт)"
