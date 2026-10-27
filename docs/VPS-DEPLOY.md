# Переезд на свой VPS: пошагово

Зачем: на Amvera недоступен наш TLS (терминирует хостинг), поэтому обрывы на маршрутах
через ТСПУ лечатся только тикетом в поддержку. На своём VPS мы сами задаём
`ssl_protocols TLSv1.2;` в nginx — и проблема закрывается без ожидания.

Плюс к этому на одном сервере живут все боты: Postgres, Redis, nginx и контейнеры.
Пятый бот не добавляет к счёту ничего, кроме десятков мегабайт памяти.

## 0. Размер сервера и ОС

| Параметр | Рекомендую | Минимум | Почему |
|---|---|---|---|
| ОС | **Ubuntu 24.04 LTS (x86_64)** | Debian 12 | под неё больше всего инструкций и пакетов, docker ставится одной командой. Не берите ARM и не-LTS выпуски |
| RAM | **4 ГБ** | 2 ГБ + 2 ГБ swap | см. раскладку ниже |
| CPU | **2 vCPU** (shared/burstable) | 1 vCPU | бот почти всё время ждёт сеть и базу; 2 ядра нужны в основном для docker build |
| Диск | **40 ГБ NVMe** | 20 ГБ | образы docker ~3–4 ГБ, база мегабайты, дампы копятся; HDD не берите |
| Сеть | 1 Гбит/с, без лимита | 100 Мбит/с | фото из мини-приложения идут через сервер в MAX |

Раскладка памяти для пяти ботов и одной базы:

| Что | Память |
|---|---|
| ОС + docker | 300–400 МБ |
| PostgreSQL 16 (shared_buffers 256 МБ) | 300–500 МБ |
| Redis | 50–100 МБ |
| nginx + certbot | 50 МБ |
| бот (aiohttp + пул psycopg2) | 150–250 МБ × ботов |
| **Итого типично** | **2,0–2,5 ГБ**, пики на сборке и pg_dump — ещё +0,5–1 ГБ |

Отсюда 2 ГБ — впритык: сборка образа может уронить бота по OOM. 8 ГБ не нужны.

SWAP на всякий случай (2 ГБ, пригодится при сборке):

`ash
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
`


- VPS 4 ГБ RAM / 2 vCPU / 40 ГБ NVMe в российском ЦОД (Timeweb, Reg.ru, Aeza, RUVDS,
  Selectel — где дешевле в моменте).
- Домен (или бесплатный поддомен на старте) — см. `docs/DOMAIN.md`.
- Доступ к панели MAX для партнёров: там переключается вебхук и URL мини-приложения.

## 0.1. Что выбирать в панели провайдера (пример: Aeza)

В каталоге Aeza при заказе VPS предлагают «программы для установки». Ставить нужно
**одну вещь — Docker**, всё остальное либо дублирует наши контейнеры, либо конфликтует
с ними по портам.

| Пункт каталога | Брать? | Почему |
|---|---|---|
| **Docker** | **да** | наш стек целиком в compose; экономит шаг установки |
| PostgreSQL | нет | база у нас в контейнере (postgres:16), со своими настройками и томом; их пакет займёт те же 5432 |
| Mailcow / почтовые | **нет на этот сервер** | Mailcow требует 6+ ГБ RAM и свои nginx/Postgres/Redis на 80/443 — на 4 ГБ рядом с ботами он уронит всё; плюс нужен PTR и открытый порт 25. Для домена проще Яндекс 360, для «своего» почтовика — отдельный VPS |
| Coolify, Dokploy, k3s | нет | ставят свой прокси на 80/443 и перехватывают трафик у nginx |
| FastPanel, HestiaCP, ISPmanager, TinyCP | нет | панели для сайтов: занимают порты и меняют конфиг nginx |
| Prometheus + Grafana | пока нет | +0,5–1 ГБ RAM; вернёмся, если понадобится мониторинг |
| MinIO | пока нет | бэкапы делаем локально, офсайт добавим позже |
| Gitea / Forgejo / GitLab / Jenkins | нет | репозиторий уже на GitHub, GitLab съест всю память |
| LAMP / LEMP / Django / Node.js / Tomcat / Bun | нет | приложение на Python в своём образе |
| Vaultwarden, медиа, игры, AI-стек | нет | не по делу |

**ОС:** если каталог программ доступен только для Ubuntu 26.04 LTS — берите её (это LTS,
поддержка до 2031). Если доступна 24.04 LTS — тоже хорошо, Docker поставим руками
(две команды). Не берите не-LTS и ARM-сборки.

**SSH-ключ:** вставьте публичный ключ в панели, пароль по SSH потом отключим.


```bash
# от root
adduser --disabled-password --gecos "" deploy
usermod -aG sudo deploy
rsync --archive --chown=deploy:deploy ~/.ssh /home/deploy/

apt update && apt upgrade -y
apt install -y docker.io docker-compose-v2 git ufw fail2ban

# SSH: только ключи, только deploy
sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
systemctl restart ssh

ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
```

Проверка: `docker run --rm hello-world` работает от пользователя `deploy`
(добавьте его в группу `docker`: `usermod -aG docker deploy` и перелогиньтесь).

## 2. Код на сервере

```bash
su - deploy
git clone https://github.com/VKmoto/city-marketplace-bot.git /srv/bots/city-marketplace-bot
```

Каталог `deploy/` лежит в репозитории и содержит всё нужное:

| Файл | Что делает |
|---|---|
| `deploy/Dockerfile` | образ бота (slim-Python, непривилегированный пользователь) |
| `deploy/docker-compose.yml` | postgres, redis, nginx, certbot и контейнеры ботов |
| `deploy/nginx.conf` | наш TLS (только 1.2), проксирование вебхука и мини-приложения |
| `deploy/backup.sh` | ежедневный `pg_dump` + копия сертификатов |
| `deploy/deploy.sh` | pull → сборка → запуск → проверка |

## 3. Переменные окружения

`.env` — тот же список, что на Amvera, но адреса базы и Redis теперь локальные:

```ini
MAX_BOT_TOKEN=...
WEBHOOK_SECRET=...
WEBHOOK_URL=https://market.example.ru
ADMIN_USER_ID=...
LEGAL_VERSION=2026-10-25

# Локальные сервисы вместо Amvera
DATABASE_URL=postgresql://bot:ПАРОЛЬ@postgres:5432/bot
REDIS_URL=redis://redis:6379/0

# Значения для docker-compose (пароль базы)
POSTGRES_USER=bot
POSTGRES_PASSWORD=ПАРОЛЬ
POSTGRES_DB=bot

# Для deploy.sh — наружная проверка после деплоя
MINIAPP_DOMAIN=market.example.ru
```

`POSTGRES_PASSWORD` придумайте длинный; он же входит в `DATABASE_URL`.

## 4. Домен и сертификат

DNS: `A`-запись `market.example.ru` → IP сервера. Проверка: `dig +short market.example.ru`.

Первый сертификат — до запуска nginx с HTTPS (nginx стартует без сертификата,
поэтому выпускаем вручную через временный http-сервер):

```bash
cd /srv/bots/city-marketplace-bot
mkdir -p deploy/certbot/www deploy/certbot/conf

# временно: только HTTP, чтобы certbot прошёл проверку
docker run --rm -p 80:80 \
  -v "$PWD/deploy/certbot/www:/var/www/certbot" \
  nginx:alpine sh -c "nginx -g 'daemon off;'" &
sleep 3

docker run --rm \
  -v "$PWD/deploy/certbot/www:/var/www/certbot" \
  -v "$PWD/deploy/certbot/conf:/etc/letsencrypt" \
  certbot/certbot certonly --webroot -w /var/www/certbot \
  -d market.example.ru --email ваш@email --agree-tos --no-eff-email

kill %1
```

Дальше продление делает контейнер `certbot` из compose автоматически.

## 5. Запуск

```bash
cd /srv/bots/city-marketplace-bot
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml logs -f bot-market
```

Что должно быть в логах: `Доверенные сертификаты: …; максимум TLS: TLS 1.2`,
успешная установка вебхука, отсутствие ошибок базы.

Проверки:

```bash
curl -I https://market.example.ru/                     # 200 bot is alive
curl -s https://market.example.ru/api/miniapp/build    # {"build": "...", ...}
curl -s --tlsv1.2 --tls-max 1.2 https://market.example.ru/ -o /dev/null -w '%{http_code}\n'
```

## 6. Перенос данных с Amvera

Порядок важен: сначала данные, потом переключение вебхука, иначе бот на новом месте
начнёт работать с пустой базой.

```bash
# на Amvera (через её консоль) или локально, где есть доступ к базе:
pg_dump "$AMVERA_DATABASE_URL" --no-owner --clean --if-exists | gzip -9 > market.sql.gz

# на VPS:
gunzip -c market.sql.gz | docker compose -f deploy/docker-compose.yml exec -T postgres \
    psql -U bot -d bot
```

Redis переносить не нужно: там состояния FSM и кэш, они восстанавливаются сами.

## 7. Переключение MAX

1. В панели MAX для партнёров: вебхук → `https://market.example.ru/webhook`.
2. URL мини-приложения → `https://market.example.ru/app`.
3. Написать боту «Начать», пройти меню, подать тестовое объявление.
4. Проверить кнопки под постом в канале: «Подать объявление» ведёт в мини-приложение.

После проверки — остановить приложение на Amvera (не удалять неделю: это страховка).

## 8. Бэкапы

```bash
chmod +x deploy/backup.sh deploy/deploy.sh
sudo mkdir -p /srv/backups && sudo chown deploy:deploy /srv/backups

# cron: каждый день в 3:30
(crontab -l 2>/dev/null; echo "30 3 * * * cd /srv/bots/city-marketplace-bot && ./deploy/backup.sh >> /var/log/bots-backup.log 2>&1") | crontab -
```

Восстановление из дампа:

```bash
gunzip -c /srv/backups/db-2026-10-27_03-30.sql.gz \
  | docker compose -f deploy/docker-compose.yml exec -T postgres psql -U bot -d bot
```

## 9. Боты на разных стеках: Python и Node.js

«Приложение на Python в своём образе» — это текущий маркетплейс: deploy/Dockerfile,
образ на python:3.12-slim. Новые боты на JavaScript — это отдельные образы на `node:22-alpine` (шаблон: `deploy/node.Dockerfile`), и они прекрасно живут на той же
машине: у каждого свой контейнер, свои переменные и свой порт внутри сети Docker.

| Что | Текущий бот | Новые боты |
|---|---|---|
| Язык | Python 3.12 / aiohttp | Node.js 22 |
| Образ | deploy/Dockerfile | deploy/node.Dockerfile в каталоге бота |
| База | PostgreSQL 16 (контейнер postgres) | MySQL 8.4 (контейнер mysql, профиль mysql) |
| Кэш/состояние | Redis | Redis или MySQL — на выбор бота |
| Точка входа | python bot.py | 
ode index.js |

**Почему MySQL отдельным контейнером, а не пакетом из панели хостера:** версию,
кодировку и пароли задаём мы, обновление не ломает соседей, и всё это попадает в наши
бэкапы (deploy/backup.sh делает pg_dump и mysqldump, если MySQL поднят).

Запуск MySQL только когда он нужен:

`ash
docker compose -f deploy/docker-compose.yml --profile mysql up -d
`

В .env появятся:

`ini
MYSQL_ROOT_PASSWORD=длинный-пароль
MYSQL_DATABASE=botjs
MYSQL_USER=botjs
MYSQL_PASSWORD=другой-длинный-пароль
`

Второй бот добавляется сервисом в compose (в файле есть закомментированный пример
ot-js) и блоком server{} в nginx. Память: каждый Node-бот 80–150 МБ, MySQL
300–500 МБ — на 4 ГБ вместе с Postgres и Redis остаётся запас, но если ботов станет
больше пяти, лучше смотреть на 8 ГБ.

## 10. Новый бот на том же сервере (кратко)

1. Скопировать каталог `deploy/` или добавить сервис `bot-<имя>` в `docker-compose.yml`
   по образцу `bot-market` (свой `.env` через `env_file`).
2. Добавить `server{}` в `nginx.conf` со своим поддоменом и сертификатом.
3. Выпустить сертификат (как в шаге 4) и выполнить
   `./deploy/deploy.sh bot-<имя>`.

## Частые проблемы

| Симптом | Причина и что делать |
|---|---|
| `502` от nginx | контейнер бота не поднялся: `docker compose logs bot-market` |
| «Сертификат не найден» | не выпущен для этого домена или неверный путь в `nginx.conf` |
| Вебхук MAX «FAIL» | домен недоступен снаружи либо `WEBHOOK_SECRET` не совпадает с тем, что в MAX |
| Мини-апп «техническая заминка» | проверьте `curl https://<домен>/app` с телефона и с другого провайдера; при обрывах TLS — убедитесь, что в nginx стоит только `TLSv1.2` |
| Фото из мини-аппа не грузятся | `client_max_body_size` меньше размера фото |
| База «не инициализирована» | в `.env` остался адрес Amvera вместо `postgres:5432` |
