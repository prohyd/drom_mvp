#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker не найден. Сначала выполните раздел «Подготовка сервера» из docs/deploy-vps.md." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Плагин Docker Compose не найден. Установите docker-compose-plugin." >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  cp deploy.env.example .env
  chmod 600 .env
  echo "Создан файл .env. Укажите в нём реальный DOMAIN и при необходимости настройки источников, затем повторите запуск." >&2
  exit 1
fi

DOMAIN="$(sed -n 's/^DOMAIN=//p' .env | tail -n 1 | tr -d '\r')"
if [[ -z "$DOMAIN" || "$DOMAIN" == "check.example.ru" || "$DOMAIN" == *"://"* || "$DOMAIN" == *"/"* || "$DOMAIN" =~ [[:space:]] ]]; then
  echo "Укажите в .env корректный DOMAIN без https:// и пути, например check.example.ru. Для запуска по IP укажите IPv4-адрес." >&2
  exit 1
fi

DOMAIN_SCHEME="$(sed -n 's/^DOMAIN_SCHEME=//p' .env | tail -n 1 | tr -d '\r')"
if [[ -z "$DOMAIN_SCHEME" ]]; then
  if [[ "$DOMAIN" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    DOMAIN_SCHEME="http"
  else
    DOMAIN_SCHEME="https"
  fi
fi
if [[ "$DOMAIN_SCHEME" != "http" && "$DOMAIN_SCHEME" != "https" ]]; then
  echo "DOMAIN_SCHEME должен быть http или https." >&2
  exit 1
fi
export DOMAIN_SCHEME

docker compose -f docker-compose.prod.yml config --quiet
if ! docker compose -f docker-compose.prod.yml up -d --build --wait --wait-timeout 90; then
  docker compose -f docker-compose.prod.yml ps -a >&2
  echo "Сервисы не запустились или не прошли проверку. Посмотрите логи: docker compose -f docker-compose.prod.yml logs --tail=100" >&2
  exit 1
fi
docker compose -f docker-compose.prod.yml ps

echo "SellerCheck запущен и будет доступен по адресу $DOMAIN_SCHEME://$DOMAIN"
echo "Проверка: curl -fsS $DOMAIN_SCHEME://$DOMAIN/api/health"
