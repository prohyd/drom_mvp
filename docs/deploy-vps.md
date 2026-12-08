# Публикация SellerCheck на VPS

Production-конфигурация запускает FastAPI в одном процессе и Caddy с автоматическим HTTPS. Наружу открываются только порты 80 и 443; порт приложения 8000 остаётся доступным только внутри Docker-сети. Файл `.env` не копируется в образ и не должен попадать в Git.

## 1. Требования

- VPS с Ubuntu 22.04/24.04, минимум 1 vCPU и 1 ГБ RAM. Для нескольких одновременных проверок лучше 2 ГБ RAM.
- Домен, например `check.example.ru`.
- A-запись домена на IPv4 VPS. AAAA-запись добавляйте только при настроенном IPv6.
- SSH-доступ к серверу.

До запуска дождитесь распространения DNS-записи. Она необходима Caddy для автоматического получения TLS-сертификата.

## 2. Подготовка сервера

Команды выполняются на VPS под пользователем с `sudo`:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git ufw
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
```

Разрешите SSH и веб-трафик до включения брандмауэра:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 443/udp
sudo ufw enable
sudo ufw status
```

Если SSH работает на нестандартном порте, вместо `OpenSSH` разрешите этот порт.

## 3. Загрузка проекта

Если проект опубликован в приватном Git-репозитории, настройте доступ VPS к нему и выполните:

```bash
git clone URL_РЕПОЗИТОРИЯ sellercheck
cd sellercheck
```

Если удалённого репозитория нет, создайте готовый серверный архив на локальном компьютере. В Windows PowerShell из корня проекта:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/package-server.ps1
scp .\sellercheck-server.tar.gz ПОЛЬЗОВАТЕЛЬ@IP_VPS:~/
```

Скрипт включает только файлы, необходимые для сервера. Локальные `.env`, `.git`, `.venv`, `node_modules`, тесты и служебные файлы в архив не попадают.

Затем на VPS:

```bash
mkdir -p ~/sellercheck
tar -xzf ~/sellercheck-server.tar.gz -C ~/sellercheck
cd ~/sellercheck
```

Не переносите локальный `.env`: он может содержать локальные пути, настройки и секреты.

## 4. Настройка

```bash
cp deploy.env.example .env
nano .env
chmod 600 .env
```

Обязательно замените `DOMAIN=check.example.ru` на реальный домен без `https://`. При первом запуске рекомендуется оставить все три источника в `demo`, проверить сайт и только затем включать реальные интеграции.

Для реальных запросов ФССП и судебных дел:

```dotenv
SELLERCHECK_FSSP_MODE=live
SELLERCHECK_FSSP_CONTACT=https://ваш-домен
SELLERCHECK_SUDRF_MODE=live
SELLERCHECK_SUDRF_CONTACT=https://ваш-домен
```

После изменения контакта или режимов перезапустите сервис командой из раздела «Обновление».

Если `is-go.fssp.gov.ru` отвечает HTTP 503 только с VPS, а из локальной сети работает, вероятна блокировка адреса хостинг-провайдера. Смена заголовков её не устраняет. Укажите доверенный российский HTTP(S)-прокси в серверном `.env`:

```dotenv
SELLERCHECK_FSSP_PROXY=http://логин:пароль@адрес_прокси:порт
```

Прокси применяется только к запросам ФССП, включая продолжение после капчи; остальные источники используют прямое соединение. Не используйте бесплатные публичные прокси: через них передаются введённые персональные данные.

Для Федресурса на VPS используйте официальный REST API ЕФРСБ. Сначала можно проверить тестовый контур:

```dotenv
SELLERCHECK_FEDRESURS_MODE=rest-demo
SELLERCHECK_FEDRESURS_REST_LOGIN=логин_тестового_контура
SELLERCHECK_FEDRESURS_REST_PASSWORD=пароль_тестового_контура
```

Параметры открытого тестового доступа находятся в [официальной памятке подключения](https://fedresurs.ru/helps/bankrupt/%D0%92%D0%B0%D0%B6%D0%BD%D0%B0%D1%8F%20%D0%B8%D0%BD%D1%84%D0%BE%D1%80%D0%BC%D0%B0%D1%86%D0%B8%D1%8F%20%D0%B4%D0%BB%D1%8F%20%D0%BF%D0%BE%D0%B4%D0%BA%D0%BB%D1%8E%D1%87%D0%B5%D0%BD%D0%B8%D1%8F%20%D0%B2%D0%B5%D0%B1-%D1%81%D0%B5%D1%80%D0%B2%D0%B8%D1%81%D0%B0.pdf). Для боевых данных задайте `SELLERCHECK_FEDRESURS_MODE=rest` и учётные данные, выданные АО «Интерфакс». Порядок получения доступа, тестирования и заключения договора описан в той же памятке. Оператор может запросить IP-адрес VPS для подключения.

Режим `browser` на VPS не используйте: он открывает видимое окно на самом сервере. REST-режим работает без браузера, получает токен через `v1/auth` и вызывает официальный метод `v1/bankrupts`. Учётные данные храните только в `.env`.

Если задан `SELLERCHECK_FSSP_CAPTCHA_API_KEY`, изображения капчи передаются выбранному стороннему сервису распознавания. Ключ храните только в `.env` на VPS.

Для доступа к отзывам задайте в серверном `.env` обе переменные `SELLERCHECK_FEEDBACK_ADMIN_USERNAME` и `SELLERCHECK_FEEDBACK_ADMIN_PASSWORD`. Используйте символы ASCII, без двоеточия в имени пользователя, и отдельный стойкий пароль. После запуска откройте `https://ВАШ_ДОМЕН/admin/feedback` и введите учётные данные в диалоге браузера. Боевой конфигурации для просмотра нужны HTTPS и обе переменные. Форма на сайте продолжает принимать отзывы.

Отзывы хранятся в Docker-томе `feedback_data` по пути `/data/feedback.sqlite3`. Если меняете путь через `SELLERCHECK_FEEDBACK_DB_PATH`, оставьте файл внутри `/data`, чтобы он сохранялся при пересоздании контейнера. Обычная остановка через `docker compose down` сохраняет отзывы. Команда с флагом `-v` удаляет том вместе с базой.

## 5. Запуск

Из корня проекта на VPS:

```bash
bash scripts/server-deploy.sh
```

Скрипт проверит Docker, `.env` и домен, соберёт контейнеры и дождётся состояния `healthy` у приложения. Если `.env` ещё не существует, он создаст его из шаблона и остановится, чтобы вы могли указать реальный домен.

Тот же запуск вручную:

```bash
docker compose -f docker-compose.prod.yml up -d --build --wait --wait-timeout 90
docker compose -f docker-compose.prod.yml ps
```

Оба сервиса должны быть запущены, а `sellercheck` — иметь статус `healthy`. Проверка извне:

```bash
curl -fsS https://ВАШ_ДОМЕН/api/health
```

Ожидаемый ответ:

```json
{"status":"ok"}
```

После этого откройте `https://ВАШ_ДОМЕН` в браузере. Caddy автоматически получает и продлевает сертификат; его данные сохраняются в Docker volume `caddy_data`.

Полезные команды:

```bash
# Состояние и последние сообщения
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs --tail=100

# Логи только приложения или HTTPS-прокси
docker compose -f docker-compose.prod.yml logs --tail=100 sellercheck
docker compose -f docker-compose.prod.yml logs --tail=100 caddy

# Остановка без удаления TLS-данных
docker compose -f docker-compose.prod.yml down
```

## 6. Обновление

Загрузите новую версию в тот же каталог, из которого запущен действующий Compose-проект. Сохраните серверный `.env` и имя Compose-проекта, чтобы подключились прежние тома Caddy и отзывов. При обновлении архивом выполните на VPS:

```bash
cd ~/sellercheck
tar -xzf ~/sellercheck-server.tar.gz
nano .env
bash scripts/server-deploy.sh
```

В `.env` проверьте `DOMAIN` и существующие настройки источников. Добавьте учётные данные админки, если хотите открыть просмотр отзывов. После запуска проверьте `/api/health`, создайте проверку на тестовых данных и откройте `/admin/feedback` по HTTPS.

Активные проверки хранятся только в памяти, поэтому при обновлении или перезапуске они удаляются. Пользователям потребуется начать проверку заново. Отзывы сохраняются в `feedback_data`.

## 7. Ограничения публичной версии

- Запускайте ровно один worker Uvicorn. Сессии и ограничения частоты запросов находятся в памяти процесса; добавление workers без общего хранилища нарушит работу проверок.
- Не публикуйте порт 8000 через брандмауэр или дополнительный `ports` в Compose. Доверие заголовкам прокси рассчитано на то, что приложение доступно только через Caddy.
- HTTPS, брандмауэр и ограничение запросов не заменяют юридическую проверку оснований обработки персональных данных и условий внешних источников.
- Реальные режимы передают введённые данные внешним сервисам, описанным в [README.md](README.md). Перед их включением проверьте доступность источников с сети VPS: некоторые сайты могут ограничивать запросы с зарубежных или хостинговых IP.
- Доступные ресурсы VPS ограничивают число одновременных проверок. Начните с небольшой нагрузки и наблюдайте за памятью и внешними ошибками.
