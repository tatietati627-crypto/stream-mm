# 🚀 Telegram Video Streamer Bot (Railway Service)

Легковесный и мощный монолитный сервис для **Railway**, объединяющий **Telegram-бота** на Telethon и **веб-сервер** на `aiohttp`. Позволяет использовать ваш Telegram-канал как бесконечный хранилище видеофайлов и стримить их по прямой ссылке с поддержкой HTTP Range Requests.

---

## 🎯 Архитектура и принцип работы

1. **Без внешней базы данных:** Telegram-канал (`BIN_CHANNEL`) и опциональная супергруппа с темами (`FORUM_GROUP`) выступают хранилищами видео. Старые ссылки из `BIN_CHANNEL` (`/stream/{id}`, `/stream/br{id}`) продолжают работать без изменений, а новые загрузки при включённом `FORUM_GROUP` автоматически сортируются по темам (`Фильмы`, `Сериалы`, `Мультфильмы`, `Аниме`, `Постеры`) и получают префикс `FORUM_ID_PREFIX` (`/stream/g{id}`, `/watch/g{id}`).
2. **Логика бота:**
   - Пользователь отправляет видео или документ (до 2–4 ГБ).
   - Бот пересылает файл в `FORUM_GROUP` (в нужную тему по категории, автоматически создавая недостающие темы) или в `BIN_CHANNEL`, если `FORUM_GROUP` не задан.
   - Получив `message_id` нового сообщения, бот сразу формирует прямую ссылку:
     `{FQDN}/stream/{message_id}/video.mp4` (для `BIN_CHANNEL`) или `{FQDN}/stream/g{message_id}/video.mp4` (для `FORUM_GROUP`).
   - Пользователь получает красивый ответ с готовой ссылкой и информацией о файле.
3. **Логика веб-сервера (`aiohttp`):**
   - Эндпоинт `/stream/{code}/{filename}` (поддерживает `/stream/1042`, `/stream/br1042`, `/stream/g12`, а также `/stream/kp{kp_id}` и `/watch/kp{kp_id}`, с опциональными `?s=1&e=2` для сериалов) читает медиа из сообщения нужного хранилища (либо при отсутствии автоматически подтягивает тайтл по `kp{kp_id}` у `SOURCE_BOT`).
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
| `BIN_CHANNEL` | `int` | ID legacy-канала-хранилища (обязательно со знаком минус, обычно `-100...`) | `-1001234567890` |
| `FORUM_GROUP` | `int` | Опционально: ID супергруппы с включёнными темами для новых загрузок по категориям | `-1001234567891` |
| `FORUM_ID_PREFIX` | `str` | Префикс кодов и ссылок для `FORUM_GROUP` (по умолчанию `g` -> `g12`) | `g` |
| `ID_PREFIX` | `str` | Префикс кодов для `BIN_CHANNEL` (по умолчанию `br` -> `br246`) | `br` |
| `FQDN` | `str` | Публичный URL вашего сервиса на Railway (без слэша на конце) | `https://xxx.up.railway.app` |
| `PORT` | `int` | Порт сервера (Railway задает автоматически) | `8080` |
| `SOURCE_BOT` | `str` | Username внешнего inline-бота для автоимпорта | `kinosmotrubot` |
| `USER_SESSION_STRING` | `str` | Строковая сессия Telethon (`StringSession`) клиентского аккаунта | `1BQANOTE...` |
| `IMGBB_API_KEY` | `str` | API-ключ `api.imgbb.com` для загрузки обложек | `abcdef123456...` |
| `ADMIN_ID` | `int` | Числовой Telegram ID администратора для команд управления и `/grab` | `8370006396` |
| `KINOPOISK_API_KEY` | `str` | API-токен Кинопоиска (`kinopoiskapiunofficial.tech` или `poiskkino.dev`) | `xxxx-xxxx-...` |
| `KINOPOISK_API_PROVIDER` | `str` | Провайдер API (`auto`, `unofficial` или `poiskkino`) | `auto` |
| `TMDB_API_KEY` | `str` | API-ключ (v3) или Read Access Token (v4) с [themoviedb.org](https://www.themoviedb.org/settings/api) для TMDB ID, IMDb ID, актёров, режиссёра и трейлеров | `eyJhbGci...` |
| `OMDB_API_KEY` | `str` | API-ключ с [omdbapi.com](https://www.omdbapi.com/apikey.aspx) для рейтинга IMDb, Rotten Tomatoes, возрастного рейтинга и поиска по `tt`-ID | `your-omdb-key` |
| `SEND_POSTER_TO_BIN` | `bool` | Отправлять ли постер с `kp_id` в хранилище (`true`/`false`) | `true` |
| `API_SECRET` | `str` | Секретный Bearer-токен для защищённых роутов `/api/catalog` и `/api/title/{id}` | `секретный-токен` |
| `SITE_WEBHOOK_URL` | `str` | Опционально: URL эндпоинта сайта для мгновенного Push-вебхука (`POST`) | `https://mysite.com/api/sync-from-bot` |
| `SITE_WEBHOOK_SECRET` | `str` | Bearer-токен для авторизации запросов вебхука (если не задан — используется `API_SECRET`) | `секретный-токен` |
| `WEBHOOK_INCLUDE_UNBOUND` | `bool` | Отправлять ли в вебхук видео без `kp_id` (по умолчанию `false` — только с `kp_id`) | `false` |

> ⚠️ **ВАЖНО:** Добавьте бота в `BIN_CHANNEL` (право публикации сообщений), а если используете `FORUM_GROUP` — включите в супергруппе **Темы (Topics)** и выдайте боту права администратора, включая **Управление темами (Manage Topics)**. Для массового граббинга через user-аккаунт (`USER_SESSION_STRING`) также добавьте user-аккаунт участником в `FORUM_GROUP`.

---

## 🤖 Команды массового импорта и управления

- `/grab` + список (названия, `kp2213` или `tt0120338`, каждое с новой строки) — умный фоновый импорт: сначала ищет `kp_id` / `imdb_id` и постер через Кинопоиск, TMDB и OMDb, отправляет `kp{id}` или `tt{id}` боту `SOURCE_BOT` (с автоматическим fallback на `tt`-ID, если по `kp{id}` не найдено), а при необходимости — через `inline_query`. Публикует постер и ID в хранилище, формирует отчёт и готовый `.json` для сайта.
- `/grab_top [категория] [число]` — массовая автовыгрузка до 500+ тайтлов из Кинопоиска: по умолчанию (`/grab_top 450`) качает **все типы подряд** (фильмы, сериалы со всеми сезонами и сериями, мультики, аниме), причём `450` считает именно **тайтлы**, а не отдельные серии. Для точного фильтра доступны `films`, `series`, `anime`, `cartoons`, `top250` или год (напр. `2024`).
- `/grab_inline` + список — классический импорт строго через `inline_query`.
- `/grab_all <запрос>` — инлайн-импорт до 10 подходящих результатов по одному поисковому запросу.
- `/app` (или `/miniapp`) — кнопка запуска встроенного Telegram Mini App кинотеатра (`https://<FQDN>/app`).
- `/grab_status` — текущий прогресс активной очереди и статистика каталога.
- `/topics` — проверить и при необходимости пересоздать все темы категорий в `FORUM_GROUP` (`Фильмы`, `Сериалы`, `Мультфильмы`, `Аниме`, `Постеры`).
- `/enrich [dry]` и `/stop_enrich` — автоподбор `kp_id` и метаданных для старых записей без Кинопоиска; `/set_kp <id> <kpID> [all]` — привязать `kp_id` вручную (поддерживает диапазоны `387-394`, `g10-g18` и многострочный список).
- `/tmdb_enrich` / `/omdb_enrich` — фоново догрузить TMDB ID, IMDb `tt`-ID, рейтинг IMDb, Rotten Tomatoes, возрастной рейтинг, актёров и режиссёров для всех тайтлов в каталоге.
- `/sync_site [dry]` — принудительно отправить весь готовый каталог (со всеми ID, рейтингами и актёрами) на сайт через `SITE_WEBHOOK_URL`.
- `/site_json [названия | all]` — выгрузить готовый `.json` в формате `src/catalog/` для уже загруженных фильмов/франшиз или всей базы канала.
- `/export` — скачать один общий `.json` в формате `src/catalog/` и общий `.txt` шаблон по выгруженным фильмам.
- `/stop_grab` (или `/stop`) — безопасная остановка текущей очереди импорта (сразу присылает общий файл по уже выгруженным фильмам).

---

## 📱 Telegram Mini App и API синхронизации

- `GET /app` (и `/miniapp`) — встроенный Telegram Mini App кинотеатр с каталогом, поиском, фильтрами по категориям, историей/прогрессом, избранным, выбором сезонов/серий и автоматической адаптацией под тему Telegram (`--tg-theme-*`). При запуске бот автоматически назначает `https://<FQDN>/app` кнопкой меню.
- `GET /api/miniapp/catalog` — JSON-лента каталога для Mini App (проверяет подпись `X-Telegram-Init-Data` при открытии внутри Telegram).
- `GET /api/catalog` (заголовок `Authorization: Bearer <API_SECRET>`) — отдаёт каталог с пагинацией (`?limit=100&offset=0`), фильтрами (`kp_id`, `tmdb_id`, `imdb_id`, `stream_id`, `bot_id`, `type`, `since`, `include_unbound=1`), всеми ID (`kp_id`, `tmdb_id`, `tmdb_type`, `imdb_id`), рейтингами (`rating_kp`, `rating_tmdb`, `rating_imdb`, `rotten_tomatoes`, `metascore`, `age_rating`), актёрами (`cast`), режиссёром, странами, описанием, постером, бэкдропом, трейлером и сезонами.
- `GET /api/title/{id}` (заголовок `Authorization: Bearer <API_SECRET>`) — поиск одной карточки по `kp_id`, `tmdb_id`, `imdb_id` (`tt0120338`), `bot_id` или строковому `stream_id` (`786`, `g12`).
- **Push Webhook (`SITE_WEBHOOK_URL`):** бот автоматически отправляет `{"event": "media.upserted", "item": ...}` при новом импорте/загрузке/привязке через `/enrich` или `/set_kp` и `{"event": "episode.deleted" | "media.deleted", ...}` при `/disable` и `/regrab`.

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
