# Unified Tool Launcher

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![PyQt6](https://img.shields.io/badge/UI-PyQt6-41CD52?logo=qt&logoColor=white)
![Version](https://img.shields.io/badge/version-2.1.0-6C8CFF)
![License](https://img.shields.io/badge/license-MIT-green)

Современный десктопный лаунчер и центр утилит для Windows (собирается в единый `.exe`), позволяющий из одного окна управлять приложениями, `.bat`/`.cmd`-скриптами (включая `zapret-discord-youtube`), профилями запуска, сетью, дисками и автозагрузкой.

---

## Возможности

### Лаунчер и управление процессами
- Добавление отдельных файлов (`.exe`, `.bat`, `.cmd`) или целых папок с автоматическим сканированием скриптов.
- Выпадающая панель действий (развёртка) под каждой карточкой: запуск/остановка, перезапуск, выбор альтернативного скрипта/конфига, открытие в Проводнике, консоль, автозапуск, режим остановки и удаление из списка.
- Корректная остановка деревьев процессов (`cmd.exe` + дочерние процессы, например `winws.exe`) без «зомби»-процессов.
- Поддержка запуска с повышением прав (UAC) при обычном старте самого лаунчера (`asInvoker`).
- **Профили (сценарии)** с настраиваемыми задержками между действиями.
- **Планировщик задач**, **глобальные горячие клавиши**, **палитра команд** и **системный трей**.
- **Настраиваемые разделы меню «Управление»:** включение и скрытие встроенных модулей через контекстное меню сайдбара или вкладку «Разделы меню» в настройках с синхронизацией быстрого меню в трее.

### Установка и обновления
- **Встроенный GitHub-установщик и автообновлятор:** установка по URL репозитория, выбор канала (`stable` / `prerelease`), тега/версии и Windows-ассета, фоновая проверка с `ETag`, сохранение пользовательских путей (`preserve_paths`), резервное копирование и откат.
- **Самообновление `.exe` (онлайн и офлайн):** проверка новых релизов на GitHub (`bronza10a/unified-tool-launcher`, с поддержкой `ETag`), скачивание со сверкой `SHA256SUMS.txt`, проверка PE-версии и безопасный откат через `.bak`.

### Встроенные утилиты
- **Disk Sweep** — безопасная очистка диска по настраиваемым правилам, с карантином и защитой от удаления занятых/системных файлов.
- **Disk Health** — просмотр состояния накопителей и свободного места.
- **Net Doctor** — комплексная диагностика сети, speedtest, рекомендации (advisor), история замеров и формирование отчётов.
- **System Monitor** — мониторинг ресурсов системы и процессов.
- **Startup Manager** — управление автозагрузкой Windows.
- **Software Manager** — просмотр установленного ПО и поиск остатков.
- **Safety Center** и **Action Journal** — контроль безопасности и журнал всех операций.

### Темы и кастомизация
- **5 встроенных пресетов:** `Soft Dark`, `Light Minimal`, `Neon / Cyberpunk`, `Pastel / Cozy`, `High Contrast`.
- Редактор пользовательских тем на лету (без перезапуска): цвета, скругление (`border-radius`), интенсивность и радиус свечения/теней, экспорт и импорт пресетов в `.json`.

---

## Хранение данных и Portable-режим

- По умолчанию данные, настройки и логи хранятся в `%APPDATA%\UnifiedToolLauncher`.
- Если создать папку `data/` рядом с `UnifiedToolLauncher.exe`, приложение автоматически переключается в **portable-режим** и хранит всё внутри неё.

---

## Установка и запуск

### Вариант 1: Готовый `.exe` (рекомендуется)
1. Перейдите на страницу **Releases**: `https://github.com/bronza10a/unified-tool-launcher/releases`
2. Скачайте `UnifiedToolLauncher.exe` (при желании проверьте контрольную сумму по `SHA256SUMS.txt`).
3. Запустите файл. Для portable-режима предварительно создайте папку `data` рядом с ним.

### Вариант 2: Запуск из исходников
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

# Сборка dist\UnifiedToolLauncher.exe
.venv\Scripts\python.exe build.py
```

Скрипт [build.py](build.py) автоматически генерирует иконку `assets/app.ico` (если отсутствует), формирует `UnifiedToolLauncher.spec` и собирает оптимизированный single-file `.exe` с помощью PyInstaller.

---

## Структура проекта

```text
.
├── assets/                  # Иконка и ресурсы приложения
├── docs/
│   ├── SPEC.md              # ТЗ и архитектура проекта
│   └── TESTING.md           # Критерии приёмки и QA-цикл
├── scripts/                 # PowerShell-скрипты QA-проверок
├── src/
│   ├── disk_sweep/          # Модуль безопасной очистки диска
│   ├── net_doctor/          # Модуль диагностики сети и speedtest
│   ├── ui/                  # Интерфейс PyQt6, окна, виджеты и диалоги
│   ├── github_client.py     # Клиент GitHub API (релизы, теги, ETag)
│   ├── github_updater.py    # Установка, обновление и откат инструментов
│   ├── process_manager.py   # Запуск и остановка деревьев процессов
│   ├── self_updater.py      # Офлайн-обновление UnifiedToolLauncher.exe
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

---

## Документация

- [Техническое задание и архитектура (SPEC.md)](docs/SPEC.md)
- [Критерии приёмки и QA (TESTING.md)](docs/TESTING.md)
- [История изменений (CHANGELOG.md)](CHANGELOG.md)
- [Участие в разработке (CONTRIBUTING.md)](CONTRIBUTING.md)

---

## Лицензия

Проект распространяется под лицензией [MIT](LICENSE).
