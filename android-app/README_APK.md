# Сборка Android APK для Kino+ (с iPad через GitHub)

Приложение **Kino+** (`plus.ikino.app`) открывает живой сайт **https://ikino.plus** с твоего сервера.
Отдельная база данных не нужна — всё работает через твой текущий сервер.

## Как собрать APK с iPad
1. Открой репозиторий на GitHub → вкладка **Actions**.
2. Слева выбери **Build Kino+ Android APK**.
3. Нажми **Run workflow**.
4. Выбери тему иконки (`dark` — чёрная с белым логотипом, `light` — белая с чёрным логотипом) и при желании номер версии → **Run workflow**.
5. Подожди ~3–5 минут.
6. Готовый файл **`KinoPlus.apk`** появится во вкладке **Releases** (и внутри **Artifacts** самой сборки) — скачивай прямо из браузера.

## Подпись релизной версии (необязательно для первого теста)
Без секретов GitHub автоматически соберёт готовый к установке **debug APK**.
Когда захочешь релизную подпись (чтобы обновления ставились поверх старой версии), добавь в `Settings → Secrets and variables → Actions`:
- `ANDROID_KEYSTORE_BASE64`
- `ANDROID_KEYSTORE_PASSWORD`
- `ANDROID_KEY_ALIAS`
- `ANDROID_KEY_PASSWORD`
