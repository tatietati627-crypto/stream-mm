# Kino+ для iOS / iPadOS (нативный SwiftUI `.ipa`)

Нативное приложение **Kino+** (`plus.ikino.ios`) для iPhone и iPad на **Swift + SwiftUI + AVPlayer** (без WebView, без API-ключей внутри IPA).

## Что внутри
- **Адаптивный Liquid Glass** (`KinoGlass.swift`): при сборке в Xcode 26 на iOS 26+ включается родной `.glassEffect(...)`, на iOS 17–25 — стеклянный фолбэк с `ultraThinMaterial` и бликовой окантовкой.
- **Фирменный дизайн сайта:** анимированная заставка `Kino+ / Britney Spears Studio`, экран «Кто смотрит?» с коллажем постеров, розово-красной дугой и синим свечением, радужный профиль `Kino+ Kids (0–12+)` с защитой PIN.
- **Вход:** QR-код (генерация оффлайн через `CoreImage`), 6-значный код Telegram, код на почту.
- **Плеер:** нативный `AVPlayerViewController` с заголовками `Origin` / `Referer` (обход 403), **PiP (картинка в картинке)**, **AirPlay**, выбором озвучки и автопереходом к следующей серии.
- **Поиск:** в стиле Netflix с широкими карточками `16:9` и системной клавиатурой iOS.

## Как собрать `.ipa`
1. Запушь папку `ios-app/` и файл `.github/workflows/build-ios-ipa.yml` в ветку `main`.
2. GitHub Actions на `macos-latest` автоматически соберёт неподписанный **`KinoPlus.ipa`** и выложит его в **Releases** (тег `ios-v1.0.0-...`).

## Как установить на iPhone / iPad
Скачай `KinoPlus.ipa` из **Releases** и установи через любой установщик:
- **SideStore / AltStore** (бесплатный Apple ID — подпись обновляется раз в 7 дней; SideStore умеет продлевать прямо по Wi-Fi без ПК).
- **Sideloadly** (через Mac/PC).
- **Платный сертификат / Apple Developer** (1 год без переподписи).
- **TrollStore** (если твоя версия iOS его поддерживает).
