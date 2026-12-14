# 🚀 Telegram Video Streamer Bot (Railway Service)

Легковесный и мощный монолитный сервис для **Railway**, объединяющий **Telegram-бота** на Telethon и **веб-сервер** на `aiohttp`. Позволяет использовать ваш Telegram-канал как бесконечный хранилище видеофайлов и стримить их по прямой ссылке с поддержкой HTTP Range Requests.

---

## 🎯 Архитектура и принцип работы

1. **Без внешней базы данных:** Telegram-канал (`BIN_CHANNEL`) выступает единым источником данных. Видео идентифицируется по `message_id` в этом канале.
2. **Логика бота:**
   - Пользователь отправляет видео или документ (до 2–4 ГБ).
   - Бот пересылает файл в канал `BIN_CHANNEL`.
   - Получив `message_id` нового сообщения из канала, бот сразу формирует прямую ссылку:
     `{FQDN}/stream/{message_id}/video.mp4`
   - Пользователь получает красивый ответ с готовой ссылкой и информацией о файле.
3. **Логика веб-сервера (`aiohttp`):**
   - Эндпоинт `/stream/{message_id}/{filename}` (а также `/stream/kp{kp_id}` и `/watch/kp{kp_id}`, с опциональными `?s=1&e=2` для сериалов) читает медиа из сообщения Telegram (либо при отсутствии в базе автоматически подтягивает тайтл по `kp{kp_id}` у `SOURCE_BOT`).
   - Поддерживает **HTTP Range Requests** (`Range: bytes=start-end`, `206 Partial Content`, `Content-Range`, `Accept-Ranges: bytes`).
   - Позволяет плееру HTML5, VLC или Smart TV выполнять мгновенную перемотку и буферизацию без скачивания всего файла на диск.

---

## 🛠 Переменные окружения (Environment Variables)

Настройте следующие переменные в панели **Railway** (Variables):

| Переменная | Тип | Описание | Пример |
| :--- | :--- | :--- | :--- |
| `API_ID` | `int` | ID приложения Telegram из [my.telegram.org](https://my.telegram.org) | `12345678` |
| `API_HASH` | `str` | Хэш приложения Telegram из [my.telegram.org](https://my.telegram.org) | `0123456789abcdef0123456...` |
| `BOT_TOKEN` | `str` | Токен бота от [@BotFather](https://t.me/BotFather) | `1234567890:ABCdef...` |
| `BIN_CHANNEL` | `int` | ID канала-хранилища (обязательно со знаком минус, обычно начинается с `-100`) | `-1001234567890` |
| `FQDN` | `str` | Публичный URL вашего сервиса на Railway (без слэша на конце) | `https://xxx.up.railway.app` |
| `PORT` | `int` | Порт сервера (Railway задает автоматически) | `8080` |
| `SOURCE_BOT` | `str` | Username внешнего inline-бота для автоимпорта | `kinosmotrubot` |
| `USER_SESSION_STRING` | `str` | Строковая сессия Telethon (`StringSession`) клиентского аккаунта | `1BQANOTE...` |
| `IMGBB_API_KEY` | `str` | API-ключ `api.imgbb.com` для загрузки обложек | `abcdef123456...` |
| `ADMIN_ID` | `int` | Числовой Telegram ID администратора для команд управления и `/grab` | `8370006396` |
| `KINOPOISK_API_KEY` | `str` | API-токен Кинопоиска (`kinopoiskapiunofficial.tech` или `poiskkino.dev`) | `xxxx-xxxx-...` |
| `KINOPOISK_API_PROVIDER` | `str` | Провайдер API (`auto`, `unofficial` или `poiskkino`) | `auto` |
| `SEND_POSTER_TO_BIN` | `bool` | Отправлять ли постер с `kp_id` в `BIN_CHANNEL` (`true`/`false`) | `true` |

> ⚠️ **ВАЖНО:** Добавьте вашего бота в канал `BIN_CHANNEL` в качестве **Администратора** с правом публикации сообщений!

---

## 🤖 Команды массового импорта

- `/grab` + список (названия или `kp2213`, каждое с новой строки) — умный фоновый импорт: сначала ищет `kp_id` и постер через API Кинопоиска, отправляет `kp{id}` боту `SOURCE_BOT`, а если не найдено — автоматически откатывается к `inline_query`. Публикует постер и `kp_id` в канал, формирует отчёт и `.json`.
- `/grab_top [категория] [число]` — массовая автовыгрузка до 500+ тайтлов из Кинопоиска: по умолчанию (`/grab_top 450`) качает **все типы подряд** (фильмы, сериалы со всеми сезонами и сериями, мультики, аниме), причём `450` считает именно **тайтлы**, а не отдельные серии. Для точного фильтра доступны `films`, `series`, `anime`, `cartoons`, `top250` или год (напр. `2024`).
- `/grab_inline` + список — классический импорт строго через `inline_query`.
- `/grab_all <запрос>` — инлайн-импорт до 10 подходящих результатов по одному поисковому запросу.
- `/grab_status` — текущий прогресс активной очереди и статистика `grabbed.json`.
- `/export` — скачать один общий файл (`grabbed_export.json` и общий `.txt` шаблон) со всеми выгруженными фильмами.
- `/stop_grab` (или `/stop`) — безопасная остановка текущей очереди импорта (сразу присылает общий файл по уже выгруженным фильмам).

---

## 🚀 Быстрый деплой на Railway

1. Склонируйте репозиторий или загрузите файлы на GitHub.
2. Перейдите на [Railway.app](https://railway.app) -> **New Project** -> **Deploy from GitHub repo**.
3. Добавьте переменные окружения в разделе **Variables**.
4. Railway автоматически обнаружит `Procfile` (`web: python3 main.py`) или `Dockerfile` и запустит сервис.

---

## 🧪 Тестирование HTTP Range Requests через curl

Проверка полного ответа:
```bash
curl -I https://xxx.up.railway.app/stream/1042/video.mp4
```

Проверка частного диапазона (первый мегабайт):
```bash
curl -i -H "Range: bytes=0-1048575" https://xxx.up.railway.app/stream/1042/video.mp4
```
Вы увидите заголовок `HTTP/1.1 206 Partial Content` и `Content-Range: bytes 0-1048575/TotalBytes`.
