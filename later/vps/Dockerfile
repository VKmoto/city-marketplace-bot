# syntax=docker/dockerfile:1
# Образ для бота: slim-Python + зависимости проекта.
# Один и тот же образ годится для маркетплейса и для остальных ботов.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# libpq нужен psycopg2, curl — для healthcheck
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Непривилегированный пользователь: боту root не нужен
RUN useradd --create-home --uid 10001 bot \
    && chown -R bot:bot /app
USER bot

EXPOSE 8080
CMD ["python", "bot.py"]
