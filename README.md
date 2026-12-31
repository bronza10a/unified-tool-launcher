# Unified Tool Launcher

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![PyQt6](https://img.shields.io/badge/UI-PyQt6-41CD52?logo=qt&logoColor=white)
![Version](https://img.shields.io/badge/version-2.4.0-6C8CFF)
![License](https://img.shields.io/badge/license-MIT-green)

Современный десктопный лаунчер и центр утилит для Windows (собирается в единый `.exe`), позволяющий из одного окна управлять приложениями, `.bat`/`.cmd`-скриптами (включая `zapret-discord-youtube`), профилями запуска, сетью, дисками и автозагрузкой.

---

## Возможности

### Лаунчер и управление процессами
- Добавление отдельных файлов (`.exe`, `.bat`, `.cmd`) или целых папок с автоматическим сканированием скриптов.
- Два режима отображения: **Плитки** (горизонтальные карточки `256×148` со статус-акцентом) и **Список** (`ToolListRow`), фильтр **Только активные** и живая телеметрия `CPU / RAM / активные` в заголовке окна.
- Выпадающая панель действий (поповер) под каждой карточкой и кнопкой `v` в списке: запуск/остановка, перезапуск, выбор альтернативного скрипта/конфига, открытие в Проводнике, консоль, автозапуск, режим остановки и удаление из списка.
- Корректная остановка деревьев процессов (`cmd.exe` + дочерние процессы, например `winws.exe`) без «зомби»-процессов.
- Поддержка запуска с повышением прав (UAC) при обычном старте самого лаунчера (`asInvoker`).
- **Профили (сценарии)** с настраиваемыми задержками между действиями.
- **Планировщик задач** (во вкладке «Темы и настройки → Планировщик»), **глобальные горячие клавиши**, **палитра команд** и **системный трей**.
- **Сгруппированный регулируемый сайдбар:** векторные иконки, перетаскиваемый разделитель `QSplitter` между «Категориями» и «Управлением» (с сохранением высоты), 5 объединённых разделов с ленивыми вкладками (`Профили`, `Диски`, `Сеть`, `Система`, `Журнал действий`), кнопка `Стоп всё` и матовое не закрывающееся меню включения/скрытия разделов с синхронизацией трея.

### Установка и обновления
- **Статический каталог `catalog.json` (без токена и без лимитов REST API):** проверка обновлений лаунчера и утилит из настраиваемого URL манифеста (`raw.githubusercontent.com` / GitHub Pages) с полной историей версий, локальным TTL-кэшем (15–30 мин), `ETag` / `If-Modified-Since` и неблокирующим офлайн-fallback (при `404` от GitHub автоматически используется `releases.atom`).
- **Гибридное автообновление через `Setup.exe` с fallback на `.exe`:** при наличии `UnifiedToolLauncher_Setup.exe` в релизе обновление загружается в `%LOCALAPPDATA%\UnifiedToolLauncher\updates\`, выполняется бэкап конфигов и списка скриптов в `data\backups\`, после чего установщик тихо обновляет приложение с сохранением пользовательских данных. При отсутствии `Setup.exe` используется прямая замена `UnifiedToolLauncher.exe`.
- **Установка из любых источников:** из каталога `catalog.json`, из чужих GitHub-репозиториев через `releases.atom` / `tags.atom`, по прямой ссылке на `.zip`/`.exe` или из локального архива/папки с сохранением пользовательских путей (`preserve_paths`).
- **Выбор любой версии и офлайн-откат:** установка и откат к любой прошлой версии лаунчера и утилит из `catalog.json` с проверкой `SHA-256`, а также быстрый офлайн-откат из локального бэкапа (`data/backups/launcher_prev` и `.bak` для лаунчера, `backups/` для утилит).

### Встроенные утилиты
- **Disk Sweep** — безопасная очистка диска по настраиваемым правилам, с карантином и защитой от удаления занятых/системных файлов.
- **Disk Health** — просмотр состояния накопителей и свободного места.
- **Net Doctor** — комплексная диагностика сети, speedtest, рекомендации (advisor), история замеров и формирование отчётов.
- **System Monitor** — мониторинг ресурсов системы и процессов.
- **Startup Manager** — управление автозагрузкой Windows.
- **Software Manager** — просмотр установленного ПО и поиск остатков.
- **Safety Center** и **Action Journal** — контроль безопасности и журнал всех операций.

### Темы и кастомизация
- **6 встроенных пресетов:** `Precision Dark`, `Soft Dark`, `Light Minimal`, `Neon / Cyberpunk`, `Pastel / Cozy`, `High Contrast`.
- Редактор пользовательских тем на лету (без перезапуска): цвета, скругление (`border-radius`), интенсивность и радиус свечения/теней, экспорт и импорт пресетов в `.json`.

---

## Хранение данных и Portable-режим

- В обычной доступной для записи папке (включая установку «Только для меня» в `%LOCALAPPDATA%\Programs\UnifiedToolLauncher`) папка `data/` со всеми подпапками (`themes`, `logs`, `backups`, `scripts`, `cache`, `disk_sweep`, `net_doctor`) создаётся автоматически рядом с `.exe`.
- Если `UnifiedToolLauncher.exe` запущен прямо с **Рабочего стола**, из **Загрузок** или из защищённой папки (`Program Files` / `Windows`), данные автоматически хранятся в `%APPDATA%\UnifiedToolLauncher`, чтобы не создавать лишние папки рядом.
- Временные файлы и логи автообновления хранятся отдельно в `%LOCALAPPDATA%\UnifiedToolLauncher\{updates,logs}`.

---

## Установка и запуск

### Вариант 1: Установщик `Setup.exe` (рекомендуется)
1. Перейдите на страницу **Releases**: `https://github.com/bronza10a/unified-tool-launcher/releases`
2. Скачайте `UnifiedToolLauncher_Setup.exe` и запустите мастер установки (RU/EN).
3. Выберите режим: **«Только для меня»** (без UAC, `%LOCALAPPDATA%\Programs\UnifiedToolLauncher`) или **«Для всех пользователей»** (с UAC, `Program Files`), и отметьте нужные ярлыки/опции.

### Вариант 2: Портативный `.exe`
1. Скачайте `UnifiedToolLauncher.exe` (при желании проверьте контрольную сумму по `SHA256SUMS.txt`).
2. Поместите файл в отдельную папку и запустите — структура `data/` создастся автоматически.

### Вариант 3: Запуск из исходников
Требования: **Windows 10/11**, **Python 3.11+**.

```powershell
git clone https://github.com/bronza10a/unified-tool-launcher.git
cd unified-tool-launcher

python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

---

## Сборка единого `.exe` и тесты

```powershell
# Запуск модульных тестов
.venv\Scripts\python.exe -m unittest discover -s tests -v

# Сборка dist\UnifiedToolLauncher.exe и dist\UnifiedToolLauncher_Setup.exe (при наличии Inno Setup 6)
.venv\Scripts\python.exe build.py
```

Скрипт [build.py](build.py) автоматически генерирует иконку `assets/app.ico` (если отсутствует), формирует `UnifiedToolLauncher.spec`, собирает оптимизированный single-file `.exe` с помощью PyInstaller и при наличии `ISCC.exe` (Inno Setup 6) компилирует `dist\UnifiedToolLauncher_Setup.exe` (поддерживаются флаги `--installer`, `--no-installer`, `--installer-only`).

---

## Структура проекта

```text
.
├── assets/                  # Иконка и ресурсы приложения
├── installer/               # Скрипт установщика Inno Setup 6 (UnifiedToolLauncher.iss)
├── scripts/                 # PowerShell-скрипты QA-проверок и update_catalog.py
├── src/
│   ├── disk_sweep/          # Модуль безопасной очистки диска
│   ├── net_doctor/          # Модуль диагностики сети и speedtest
│   ├── ui/                  # Интерфейс PyQt6, окна, виджеты и диалоги
│   ├── catalog_client.py    # Статический манифест catalog.json, TTL-кэш и SHA-256
│   ├── github_client.py     # Atom-ленты (releases.atom) и прямые загрузки без REST API и токенов
│   ├── github_updater.py    # Установка, обновление и откат инструментов
│   ├── process_manager.py   # Запуск и остановка деревьев процессов
│   ├── self_updater.py      # Самообновление UnifiedToolLauncher.exe и офлайн-бэкапы
│   ├── theme_engine.py      # Движок тем и генерация QSS
│   └── ...
├── tests/                   # Модульные тесты (unittest)
├── build.py                 # Скрипт сборки single-file .exe
├── main.py                  # Точка входа
├── requirements.txt         # Зависимости Python
├── uac_manifest.xml         # Windows-манифест (asInvoker)
├── UnifiedToolLauncher.spec # Спецификация PyInstaller
└── version_info.txt         # Информация о версии PE-файла
```
