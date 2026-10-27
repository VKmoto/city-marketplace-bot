# Образ для бота на Node.js (пример для новых ботов).
# Кладите этот файл в каталог своего бота как deploy/Dockerfile.
FROM node:22-alpine

ENV NODE_ENV=production

WORKDIR /app

# Зависимости отдельным слоем: код меняется чаще, чем package.json
COPY package*.json ./
RUN npm ci --omit=dev || npm install --omit=dev

COPY . .

RUN addgroup -S bot && adduser -S bot -G bot && chown -R bot:bot /app
USER bot

EXPOSE 8080
CMD ["node", "index.js"]
