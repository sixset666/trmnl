# TRMNL 7.5" E-Ink — сервер, эмулятор, прошивка и приложения TRMNL Tasks

Готовая инфраструктура вокруг **Waveshare 7.5" E-Ink (800×480, ч/б)** + **Waveshare e-Paper ESP32 Driver Board**.

## Состав проекта
1. **Локальный HTTP-сервер (`server/`)** — задачи (модель Microsoft To Do), погода Open-Meteo (без API-ключа), 2FA TOTP (RFC 6238), импорт пакетов **Google Authenticator `otpauth-migration://`**, двусторонний **Sync API** и 1-битный рендерер 800×480 (`48 000 байт/кадр`).
2. **Веб-эмулятор 7.5" экрана** (`http://localhost:8090`) — живое превью 800×480, переключение экранов, управление задачами/погодой/2FA, **импорт QR-скриншотов (локально через `jsQR.js`)**, фильтр того, что показывать на E-Ink, и симулятор ESP32.
3. **Кроссплатформенное приложение `TRMNL Tasks` на Rust / Tauri v2 (`app/`)** — стиль **Microsoft To Do**, оффлайн-хранение на устройстве и автоматическая фоновая синхронизация по локальной сети:
   - Готовый Windows-клиент: `dist/TRMNL-Tasks-Windows.exe`
   - Готовый подписанный Android APK (ARM64): `dist/TRMNL-Tasks-Android.apk`
4. **Прошивка ESP32 (`firmware/`)** — тонкий клиент под PlatformIO / Arduino (`GxEPD2`) с мгновенным push-обновлением от ПК.

---

## 1. Запуск сервера и веб-эмулятора

```bash
python run.py
```
Или запустите `start.bat`.

- Веб-эмулятор: `http://localhost:8090`
- Адрес в локальной сети (для ESP32, Windows-программы и Android APK): выводится при запуске (`http://<LAN_IP>:8090`, сейчас `http://192.168.100.64:8090`).

### Горячие клавиши Windows
| Комбинация | Действие |
| --- | --- |
| `Ctrl+Alt+1` | Экран «Задачи» (фильтр: Мой день + Важные / Мой день / Все / конкретный список) |
| `Ctrl+Alt+2` | Экран «Погода» |
| `Ctrl+Alt+3` | Экран «2FA» (автоскрытие через 60 сек, настраивается) |
| `Ctrl+Alt+4` | Экран «Обзор» (часы + погода + топ-5 задач + статус ESP32) |
| `Ctrl+Alt+5` | Экран «Агент» (кастомные брифинги, таблицы, метрики от MCP / AI) |
| `Ctrl+Alt+→` / `←` | Следующий / предыдущий экран |
| `Ctrl+Alt+R` | Полное обновление с очисткой E-Ink |

---

## 2. Импорт 2FA из Authenticator (`otpauth-migration://`)

1. В Google Authenticator (или совместимом приложении) выберите **Перенос аккаунтов → Экспорт аккаунтов**.
2. В веб-панели (`http://localhost:8090`) откройте вкладку **2FA** → нажмите **«Импорт из Authenticator (otpauth-migration / QR)»**.
3. Либо перетащите / вставьте (`Ctrl+V`) скриншот QR-кода (распознаётся **локально в браузере** через `server/static/vendor/jsQR.js`), либо вставьте ссылку `otpauth-migration://offline?data=...`.
4. Нажмите **«Разобрать и предпросмотр»** → проверьте список (дубликаты и неподдерживаемые `HOTP` помечаются автоматически), при желании отметьте «Удалить демо-аккаунты» → **«Импортировать выбранные»**.

---

## 3. Приложения TRMNL Tasks (Windows `.exe` и Android `.apk`)

Готовые файлы лежат в папке `dist/`:
- `dist/TRMNL-Tasks-Windows.exe` — можно запускать сразу без установки.
- `dist/TRMNL-Tasks-Android.apk` — подписанный release APK для Android ARM64. Скопируйте на телефон и установите (разрешите установку из неизвестных источников).

### Как работает оффлайн-синхронизация
- Любая новая задача, изменение, шаг, заметка, список или удаление сразу сохраняется в локальный `store.json` с флагом `pending_sync = true` и янтарным бейджем **`Ждёт сеть`**.
- Фоновый Tokio-воркер опрашивает `GET <SERVER_URL>/api/ping` (интервал по умолчанию **5 сек**, настраивается в меню шестерёнки) и при доступности сервера выполняет `POST /api/sync` (двусторонний Last-Write-Wins с защитой от гонок и tombstone-удалениями).
- После синхронизации задачи сразу обновляются на E-Ink экране (и в веб-эмуляторе через SSE).
- В `AndroidManifest.xml` включён `android:usesCleartextTraffic="true"`, поэтому локальные HTTP-адреса вида `http://192.168.x.x:8090` работают на Android без SSL.

### Пересборка приложений из исходников
```powershell
# Тесты Rust-ядра
cd d:\TRMNL\app\src-tauri
cargo test

# Сборка Windows .exe
cd d:\TRMNL\app
npx tauri build --no-bundle

# Сборка Android ARM64 APK
$env:JAVA_HOME = "C:\Program Files\Java\jdk-17"
$env:ANDROID_HOME = "D:\Android\Sdk"
$env:NDK_HOME = "D:\Android\Sdk\ndk\26.3.11579264"
npx tauri android build --apk --target aarch64
```
*(Подпись выполняется локальным keystore `app/trmnl-local.jks` через `zipalign` + `apksigner` из `D:\Android\Sdk\build-tools\34.0.0`.)*

---

## 4. HTTP API сервера

### Для клиентов TRMNL Tasks
| Метод и путь | Назначение |
| --- | --- |
| `GET /api/ping` | Проверка доступности сервера и времени (`server_time_ms`). |
| `POST /api/sync` | Двусторонняя LWW-синхронизация списков и задач (`{client_id, todos, lists}`). |
| `GET/POST /api/todos/display-filter` | Что выводить на 7.5" E-Ink (`my_day_important`, `my_day`, `all`, `list:<id>`). |
| `POST /api/2fa/import/preview` | Разбор `otpauth-migration://` / `otpauth://` и проверка дублей. |
| `POST /api/2fa/import/commit` | Массовый импорт выбранных 2FA аккаунтов. |

### Для ESP32 (Waveshare 7.5" V2)
| Направление | Метод и путь | Назначение |
| --- | --- | --- |
| `ESP32 -> Server` | `POST /api/device/heartbeat` | Телеметрия и проверка `frame_hash`. |
| `ESP32 -> Server` | `GET /api/device/frame.bin` | Ровно **48 000 байт** 1-битного буфера (инвертировано под `GxEPD2`). |
| `ESP32 -> Server` | `POST /api/device/event` | События с платы (`button_press`, `boot`, `error`). |
| `Server -> ESP32` | `POST http://<ESP32_IP>:80/refresh` | Мгновенный push-вызов обновления при хоткее. |

---

## 5. Встроенный MCP-сервер и AI-шлюз

В сервер TRMNL встроен полноценный **MCP-сервер** (`Streamable HTTP` на `http://<LAN_IP>:8090/mcp` + stdio-мост `mcp_stdio.py`):
- **17 инструментов**: управление задачами (`list_tasks`, `create_task`, `update_task`, `delete_task`, `add_task_step`, `list_todo_lists`, `create_todo_list`), экраном (`switch_screen`, `set_todo_display_filter`, `push_agent_screen`, `get_screen_snapshot`), погодой (`get_weather`, `set_weather_city`), устройством (`get_device_status`) и безопасным 2FA (`list_2fa_services` без секретов, `flash_2fa_on_screen` на N секунд, и защищённый `get_2fa_code`).
- **3 ресурса**: `trmnl://tasks/my-day`, `trmnl://weather/current`, `trmnl://device/status`.
- **2 промпта**: `morning_briefing`, `triage_tasks`.

### Подключение по HTTP (Antigravity / Cursor / VS Code / др.)
```json
{
  "mcpServers": {
    "trmnl": {
      "url": "http://127.0.0.1:8090/mcp"
    }
  }
}
```

### Подключение по stdio
```json
{
  "mcpServers": {
    "trmnl": {
      "command": "python",
      "args": ["d:\\TRMNL\\mcp_stdio.py"],
      "env": { "TRMNL_URL": "http://127.0.0.1:8090" }
    }
  }
}
```
*(Готовые конфиги для копирования в один клик доступны во вкладке **AI & MCP** веб-панели.)*

### AI-шлюз (кнопки `AI разбор`, `Разбить на шаги`, `Агент Ctrl+K`)
Настраивается во вкладке **AI & MCP** веб-панели — поддерживаются **OpenAI-совместимый API** (локальная Ollama `http://127.0.0.1:11434/v1`, LM Studio, OpenAI, OpenRouter, DeepSeek) и **Google Gemini API**. Ключ хранится только на сервере, не в APK.

Даже без запущенной LLM кнопки `AI разбор` и `Агент` работают в локальном эвристическом режиме (понимают «сегодня», «завтра», «важно», переключение экранов, добавление задач и вывод текста на `[5] Агент`).

---

## 6. Прошивка ESP32
Перед прошивкой впишите `WIFI_SSID`, `WIFI_PASSWORD` и `SERVER_URL` в `firmware/include/config.h`.
Распиновка **Waveshare e-Paper ESP32 Driver Board**: `SCK=13, MISO=12, MOSI=14, CS=15, DC=27, RST=26, BUSY=25`.

```bash
cd firmware
pio run -t upload
pio device monitor
```
