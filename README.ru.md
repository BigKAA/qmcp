# qmcp - QDrant MCP Server для OpenCode

[![Версия](https://img.shields.io/badge/version-0.4.1-blue.svg)](https://github.com/BigKAA/qmcp)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://python.org/)
[![Лицензия](https://img.shields.io/badge/license-Apache%202.0-green.svg)](https://opensource.org/licenses/Apache-2.0)
[![MCP](https://img.shields.io/badge/MCP-Server-blue.svg)](https://modelcontextprotocol.io/)

**Сервер семантического поиска кода и документации с использованием векторной базы данных Qdrant.**

**Язык:** [English](./README.md) | Русский

## Возможности

- **Семантический поиск**: Находите код и документацию с помощью запросов на естественном языке
- **Поддержка нескольких языков**: Python, Go, JavaScript, TypeScript, Java, C#, Markdown
- **Конфиги, скрипты и шаблоны**: Индексируются и простые текстовые форматы — shell-скрипты, конфиги INI/TOML/systemd, YAML, JSON, шаблоны HTML/Jinja, CSS, SQL, правила nftables, `Makefile`/`Dockerfile`; нарезка по структуре формата (функции, секции, ключи верхнего уровня, правила CSS)
- **Посекционные чанки Markdown**: Markdown-файлы режутся на секции (заголовки `##`/`###`) с точными границами строк — поиск указывает на конкретную секцию, а не на весь файл; хвосты файлов длиннее 10 КБ тоже индексируются
- **Компактный ответ поиска**: Поиск возвращает только указатели (`file_path`, `line_start`, `line_end`, `type`, `name`) — достаточно для адресного чтения, без раздувания контекста
- **Автоматическое обновление**: Следит за изменениями файлов и автоматически переиндексирует
- **Инкрементальная индексация**: Индексирует только изменённые файлы
- **Поддержка .gitignore**: Учитывает корневой, вложенные и родительские `.gitignore` с семантикой git (последнее совпавшее правило побеждает, работает `!`-отрицание, исключённый каталог пропускается целиком) и всегда исключает `node_modules`, `venv`/`.venv`, `vendor`, `build`/`dist`, `__pycache__`, каталоги кешей и IDE, скрытые каталоги и скрытые файлы вроде `.env`
- **Очистка**: Удаляет устаревшие векторы для удалённых/изменённых файлов
- **Диагностика**: Инструменты для понимания того, что проиндексировано
- **OpenCode Skill**: Интерфейс на естественном языке для управления Qdrant

## Установка

### Через PyPI (Рекомендуется)

```bash
pip install qmcp-qdrant
```

### Через uv

```bash
uv tool install qmcp-qdrant
```

### Из исходников

```bash
git clone https://github.com/BigKAA/qmcp.git
cd qmcp
make install
```

## Обновление

### Через uv (Рекомендуется)

```bash
uv tool upgrade qmcp-qdrant
```

### Через pip

```bash
pip install --upgrade qmcp-qdrant
```

## Быстрый старт

### 1. Убедитесь, что Qdrant запущен

Для Kubernetes см. [Qdrant on Kubernetes](https://github.com/BigKAA/youtube/tree/master/Utils/Qdrant).

### 2. Добавьте MCP Server в OpenCode

```bash
opencode mcp add qmcp-qdrant qmcp-qdrant
```

> ⚠️ **Примечание**: Переменные окружения необходимо указать в файле `~/.config/opencode/opencode.json`.

## Конфигурация

| Переменная окружения | По умолчанию | Описание |
|---------------------|-------------|----------|
| `QDRANT_URL` | `http://localhost:6333` | URL сервера Qdrant |
| `QDRANT_API_KEY` | (нет) | API ключ Qdrant (опционально) |
| `TRANSPORT` | `stdio` | MCP-транспорт: `stdio`, `streamable-http`, `sse` |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Адрес привязки для HTTP-транспортов |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Модель эмбеддингов |
| `EMBEDDING_CACHE_DIR` | (системный tmp) | Кастомная директория для кэша модели |
| `EMBEDDING_THREADS` | `min(4, число ядер)` | Потоки ONNX-инференса на процесс |
| `WATCH_PATHS` | `/data/repo` | Базовые пути для отслеживания при старте (только HTTP-транспорты, см. `WATCH_AUTOSTART`) |
| `WATCH_AUTOSTART` | `auto` | Запускать watcher при старте сервера. `auto`: вкл для HTTP-транспортов, выкл для stdio; `true`/`false` переопределяет |
| `IDLE_TIMEOUT_SECONDS` | `1800` | Завершать простой stdio-сервер после стольких секунд без MCP-трафика; клиент пересоздаст его при следующем вызове. `0` отключает |
| `REPLACEMENT_GRACE_SECONDS` | `300` | Сколько сервер должен простоять, прежде чем уйти после замещения более новым экземпляром |
| `BATCH_SIZE` | `50` | Размер пакета для индексации |
| `INDEX_LOCK_DIR` | `~/.cache/qmcp-locks` | Директория межпроцессных блокировок и реестра stdio-экземпляров |
| `DEBOUNCE_SECONDS` | `5` | Задержка debounce |
| `LOG_LEVEL` | `INFO` | Уровень логирования |
| `LOG_FORMAT` | `text` | Формат логов (`text` или `json`) |

> 💡 **Кэш модели**: Установите `EMBEDDING_CACHE_DIR` для сохранения модели между запусками. Первый запуск загружает модель (~13MB), последующие используют кэш.

> 💡 **Несколько клиентов, одна машина**: каждый MCP-клиент порождает свой
> процесс qmcp со своей копией модели эмбеддингов. qmcp дедуплицирует
> индексацию межпроцессными блокировками (`INDEX_LOCK_DIR`), выбирает
> единственного лидера watcher'а на машину (см.
> [Жизненный цикл процессов](#жизненный-цикл-процессов-и-гигиена-ресурсов)) и
> ограничивает потоки ONNX (`EMBEDDING_THREADS`, по умолчанию 4), чтобы N
> процессов не заняли все ядра. Держите `WATCH_PATHS` ограниченным деревьями,
> с которыми реально работаете - путь размером с монорепозиторий заставит
> с событийным watcher'ом (FSEvents/inotify) даже путь размером с монорепозиторий стоит ~0 CPU в простое - периодических обходов больше нет.

> 💡 **Примеры WATCH_PATHS**:
> - Один путь: `WATCH_PATHS=/home/user/project`
> - Несколько путей: `WATCH_PATHS=/home/user/project,/home/user/docs`
> - JSON-массив: `WATCH_PATHS=["/home/user/project", "/home/user/docs"]`

### 3. Готово!

OpenCode автоматически найдёт и использует инструменты семантического поиска.

### Ручная настройка (Альтернатива)

Если команда `opencode mcp add` не работает, отредактируйте `~/.config/opencode/opencode.json` напрямую:

```json
{
  "mcp": {
    "qmcp-qdrant": {
      "type": "local",
      "command": ["qmcp-qdrant"],
      "environment": {
        "QDRANT_URL": "http://192.168.218.190:6333",
        "WATCH_PATHS": "/home/user/shared-docs,/home/user/shared-snippets"
      }
    }
  }
}
```

Для Python модуля:
```json
{
  "mcp": {
    "qmcp-qdrant": {
      "type": "local",
      "command": ["python", "-m", "qmcp.server"],
      "environment": {
        "QDRANT_URL": "http://192.168.218.190:6333",
        "WATCH_PATHS": "/home/user/shared-docs,/home/user/shared-snippets"
      }
    }
  }
}
```

## Примечания об индексации

> ⚠️ **Важно**: Полная индексация и переиндексация больших проектов может занять значительное время (минуты или часы в зависимости от размера проекта).

Для больших кодовых баз предпочитайте:
- **Инкрементальную переиндексацию** (`mode="incremental"`) — обновляет только изменённые файлы на основе хэшей содержимого
- **Наблюдатель за файлами** — включает автоматическое обновление при изменении файлов

### Чанкинг Markdown

Markdown-файлы режутся на секции (по умолчанию заголовки `##` и `###`). Секции длиннее 8 КБ дополнительно режутся по границам абзацев, но никогда внутри блоков кода. Каждый чанк несёт точные `line_start`/`line_end`, поэтому результат `qdrant_search` указывает на конкретную секцию для адресного чтения.

Файлы без заголовков остаются одним чанком `document` (с нарезкой по абзацам при превышении размера).

> ⚠️ **BREAKING (существующие коллекции)**: Схема чанков изменилась (посекционные чанки вместо одного чанка на markdown-файл). Существующие markdown-коллекции **обязательно требуют полной переиндексации** после обновления:
>
> ```python
> qdrant_reindex(path="/path/to/project", collection="docs", mode="full")
> ```
>
> Инкрементальная переиндексация не мигрирует неизменённые файлы — они останутся в старой схеме один-чанк-на-файл до полной переиндексации.

### Замечание о пороге score

Дефолтный `score_threshold=0.7` откалиброван под `bge-*` модели эмбеддингов. Для моделей `paraphrase-multilingual-*` топовый скор обычно ~0.64, и дефолтный порог отсекает все результаты — явно снижайте порог для этих моделей.

### Стратегия автоматической индексации

`qmcp` поддерживает автоматическую индексацию на двух уровнях:

1. **Уровень запуска сервера (HTTP-демон)** — общий демон `streamable-http` при старте включает watcher для путей из `WATCH_PATHS`, потому что он единственный индексатор на машине. Per-connection stdio-сервер watcher **не** автостартует (N клиентов = N поллеров файловой системы); переопределяется через `WATCH_AUTOSTART=true`.
2. **Уровень workspace-сессии** — агент проверяет состояние watcher для текущего workspace и вызывает `qdrant_watch_ensure(paths=[workspace_root])`, если путь workspace отсутствует в наблюдаемых путях. Для stdio-серверов это основной способ включить отслеживание.

Рекомендуемый сценарий для каждого нового workspace:

```python
status = qdrant_get_status()

# Если watcher не активен или текущий репозиторий не покрыт,
# безопасно расширяем список путей без потери других проектов.
qdrant_watch_ensure(paths=["/absolute/path/to/current/workspace"])
```

`qdrant_watch_ensure` объединяет текущий workspace с уже отслеживаемыми путями и `WATCH_PATHS`, поэтому безопасен для одного глобального MCP, который используется в нескольких проектах. Когда несколько процессов qmcp наблюдают одни пути, межпроцессная блокировка гарантирует, что файловую систему опрашивает ровно один из них; остальные простаивают в standby (роль видна в `watcher_role` статуса `qdrant_get_status`: `leader`/`standby`) и автоматически повышаются при смерти лидера.

## Жизненный цикл процессов и гигиена ресурсов

stdio MCP-сервер порождается на каждое соединение клиента, и клиенты не
всегда прибирают за собой: брошенное соединение не даёт EOF, если fd пайпа
унаследовал терминал или супервизор, а *живой* родитель при переподключении
оставляет старую копию работать. Накопившиеся копии держали по модели
эмбеддингов и поллеру файловой системы (инцидент перегрева CPU 2026-11:
7 копий одновременно, ~126% CPU, 15 ГБ memory pressure). Теперь stdio-сервер
ограничивает собственное время жизни тремя механизмами (все отключены для
`streamable-http`/`sse`, чьё время жизни принадлежит service manager'у):

| Механизм | Триггер | По умолчанию |
|---|---|---|
| Orphan | Родительский процесс умер (`os.getppid()` изменился) | всегда включён |
| Idle | Нет входящего MCP-трафика `IDLE_TIMEOUT_SECONDS` | 1800 с (`0` отключает) |
| Replacement | Зарегистрировался более новый экземпляр от того же клиента, а этот простаивает дольше `REPLACEMENT_GRACE_SECONDS` | grace 300 с |

Подробности:

- Активность фиксируется MCP-middleware, оборачивающим **каждое** входящее
  сообщение (handshake, ping, вызовы инструментов): молчащее, но живое
  соединение остаётся жить, а брошенное (сообщений нет вообще) позволяет
  серверу завершиться; выполняющиеся запросы и задачи индексации откладывают
  выход.
- Клиент пересоздаёт сервер при следующем вызове инструмента, поэтому выход
  по простою незаметен при обычной работе.
- После возврата `run()` (клиент отключился) точки входа жёстко завершают
  процесс - ни один зависший поток не удержит мёртвое соединение.
- Watcher существует в единственном экземпляре на машину (leader lock в
  `INDEX_LOCK_DIR`), поэтому даже забытые копии не умножают стоимость отслеживания.

Диагностика и ручная приборка копий, оставшихся с версий до 0.3.5:

```bash
# найти запущенные копии
ps -eo pid,ppid,%cpu,etime,command | grep -E 'qmcp(-qdrant)?' | grep -v grep

# прибрать их (активные клиенты пересоздадут при следующем обращении)
kill <PID...>
```

## Развёртывание: общий HTTP-демон (рекомендуется для multi-client станций)

При stdio каждый MCP-клиент (OpenCode, Zed, ZCode, CLI-агенты) порождает свой
процесс qmcp - per-connection процессы by design, и именно их гигиену
обеспечивают механизмы выше. Для станции с несколькими MCP-клиентами
рекомендуемая альтернатива - **один общий демон `streamable-http`**: один
процесс, одна модель эмбеддингов, один watcher и вообще никаких
per-connection процессов, которые могли бы осиротеть.

```bash
TRANSPORT=streamable-http HOST=127.0.0.1 PORT=8000 \
WATCH_PATHS=/Users/me/projects,/Users/me/docs \
qmcp-qdrant
```

Клиенты подключаются по URL вместо команды (пример OpenCode):

```json
{
  "mcp": {
    "qmcp-qdrant": {
      "type": "remote",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

### macOS: launchd

`~/Library/LaunchAgents/com.qmcp.qdrant.plist` - стартует при логине,
перезапускается при падении, пишет логи в `~/Library/Logs/qmcp.log`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.qmcp.qdrant</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/me/.local/bin/qmcp-qdrant</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>TRANSPORT</key><string>streamable-http</string>
    <key>HOST</key><string>127.0.0.1</string>
    <key>PORT</key><string>8000</string>
    <key>QDRANT_URL</key><string>http://192.168.218.190:6333</string>
    <key>WATCH_PATHS</key><string>/Users/me/projects,/Users/me/docs</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/Users/me/Library/Logs/qmcp.log</string>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.qmcp.qdrant.plist
```

### Linux: systemd (user unit)

`~/.config/systemd/user/qmcp.service`:

```ini
[Unit]
Description=qmcp - Qdrant MCP server (shared daemon)

[Service]
Environment=TRANSPORT=streamable-http
Environment=HOST=127.0.0.1
Environment=PORT=8000
Environment=WATCH_PATHS=/home/me/projects,/home/me/docs
ExecStart=/home/me/.local/bin/qmcp-qdrant
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now qmcp
```

> ⚠️ **Безопасность**: привязывайтесь к `127.0.0.1` - у демона нет
> аутентификации, и любой, кто достучится до порта, сможет искать и менять
> ваши индексы.

## MCP Инструменты

### Поиск и индексация

| Инструмент | Описание |
|------------|---------|
| `qdrant_search` | Семантический поиск в коде/документации |
| `qdrant_index_directory` | Индексировать директорию |
| `qdrant_reindex` | Переиндексировать (полное или инкрементальное) |

#### Маски индексации

`qdrant_index_directory` принимает список `patterns`. По умолчанию он покрывает
парсируемые языки (`*.py`, `*.go`, `*.js`, `*.ts`, `*.java`, `*.cs`, `*.md`) и
простые текстовые форматы (`*.sh`, `*.bash`, `*.zsh`, `*.conf`, `*.cfg`,
`*.ini`, `*.toml`, `*.service`, `*.yaml`, `*.yml`, `*.json`, `*.html`,
`*.jinja`, `*.j2`, `*.css`, `*.scss`, `*.sql`, `*.nft`), а также файлы,
находимые по имени (`Makefile*`, `Dockerfile*`, `*.env.example`). Маски
сопоставляются как в `.gitignore` — с путём относительно корня индексации
(posix):

| Маска | Что находит |
|-------|-------------|
| `*.py` | Файлы с таким расширением на любой глубине |
| `AGENTS.md` | Файлы с точным именем на любой глубине |
| `Makefile*` | Маска по имени на любой глубине (`Makefile`, `Dockerfile.dev`, ...) |
| `*` | Все файлы |
| `etc/*.conf`, `src/**/*.py` | Путь относительно корня индексации |

Пустые маски игнорируются. Независимо от масок индексатор не заходит в
`node_modules/`, `venv/`, `.venv/`, `vendor/`, `build/`, `dist/`,
`__pycache__/`, каталоги кешей и IDE и любые скрытые каталоги, а также не
возвращает скрытые файлы (`.env` и подобные). Ключи и сертификаты не
индексируются и по имени (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, ...)
даже если маска их покрывает. Файлы, игнорируемые `.gitignore`, тоже не
индексируются — корневой, вложенные и родительские `.gitignore` применяются
вместе, `!`-отрицание работает, а каталог, исключённый `.gitignore`,
пропускается целиком.

Простые текстовые форматы обрабатывает парсер простого текста: небольшие
файлы (до 80 строк) остаются целиком, крупные режутся по структуре формата —
функции shell, заголовки `[секций]`, YAML-документы и ключи верхнего уровня,
блоки правил CSS, ключи верхнего уровня JSON; блок комментария прямо над
чанком становится его docstring. Не-UTF-8 файлы, файлы больше 1 МБ и
минифицированные сборки пропускаются.

> 💡 **Совет**: Используйте `qdrant_search` с фильтрами для точных результатов:
> - `chunk_type` — фильтр по типу кода (function_def, class_def и т.д.)
> - `symbol_name` — найти точный символ по имени
> - `language` — фильтр по языку программирования
>
> Подробные примеры см. в [docs/STRUCTURED_METADATA.ru.md](./docs/STRUCTURED_METADATA.ru.md).

### Управление коллекциями

| Инструмент | Описание |
|------------|---------|
| `qdrant_list_collections` | Список всех коллекций |
| `qdrant_get_collection_info` | Информация о коллекции |
| `qdrant_delete_collection` | Удалить коллекцию |

### Диагностика и интроспекция

| Инструмент | Описание |
|------------|---------|
| `qdrant_diagnose_collection` | Полная диагностика коллекции — векторы, файлы, типы, проблемы |
| `qdrant_list_indexed_files` | Постраничный список проиндексированных файлов с метаданными |
| `qdrant_diff_collection` | Сравнение состояния Qdrant с файловой системой (orphans, missing, modified) |

### Обслуживание

| Инструмент | Описание |
|------------|---------|
| `qdrant_cleanup` | Очистка устаревших векторов (поддержка dry-run) |
| `qdrant_watch_start` | Запустить наблюдатель за файлами |
| `qdrant_watch_ensure` | Гарантировать наблюдение за workspace без потери других проектов |
| `qdrant_watch_stop` | Остановить наблюдатель за файлами |
| `qdrant_get_status` | Статус сервера |

### Примеры использования диагностических инструментов

```bash
# Диагностика коллекции — посмотреть что проиндексировано, типы файлов, проблемы
qdrant_diagnose_collection(collection="myproject")

# Список проиндексированных файлов с пагинацией
qdrant_list_indexed_files(collection="myproject", limit=50, offset=0)

# Фильтрация по типу файла
qdrant_list_indexed_files(collection="myproject", file_type=".py")

# Сравнение состояния Qdrant с файловой системой
qdrant_diff_collection(collection="myproject", repo_path="/path/to/repo")
```

## OpenCode Skill

Проект включает OpenCode skill для управления Qdrant на естественном языке.

### Установка

```bash
# скопируйте skill в директорию OpenCode skills
cp -r skills/qmcp-manager ~/.config/opencode/skills/
```

### Использование

После установки OpenCode автоматически активирует skill когда вы спросите:

| Запрос | Что происходит |
|--------|---------------|
| `what's indexed in my Qdrant?` | Диагностирует коллекцию и показывает ст��тистику |
| `show collection stats` | Список всех коллекций с количеством векторов |
| `clean up orphans in my index` | Находит и показывает удаление осиротевших векторов |
| `diagnose my index` | Полная диагностика с проблемами и списком файлов |
| `compare index with /path/to/repo` | Показывает orphans, missing и modified файлы |
| `find missing files` | Список файлов на диске, но не в индексе |
| `is my index up to date?` | Сравнивает хэши для обнаружения изменений |

### Workflows предоставляемые Skill

1. **Quick Status** — Проверка состояния коллекции с `qdrant_list_collections`
2. **Full Diagnostics** — Детальный анализ с `qdrant_diagnose_collection`
3. **Diff** — Сравнение Qdrant с файловой системой через `qdrant_diff_collection`
4. **Safe Cleanup** — Предпросмотр с dry-run, затем подтверждение удаления
5. **Smart Reindex** — Инкрементальные обновления на основе хэшей файлов

### Расположение Skill

```
skills/qmcp-manager/SKILL.md
```

## Управление MCP Servers

```bash
opencode mcp list          # Список всех MCP серверов
opencode mcp debug qmcp-qdrant     # Отладка проблем подключения
opencode mcp logout qmcp-qdrant    # Удалить MCP сервер
```

## Разработка

```bash
make install      # Установить зависимости
make test         # Запустить тесты
make lint         # Линтинг кода
make format       # Форматирование кода
mcp-dev      # Запуск с MCP inspector
```

## Решение проблем

Если вы столкнулись с проблемами, см. [Руководство по решению пробл��м](./docs/TROUBLESHOOTING.md):

- **[Проблемы с моделью эмбеддингов](./docs/TROUBLESHOOTING.md#embedding-model-issues)** — диагностика и исправление `indexed_vectors_count: 0`
- **[Проблемы с подключением](./docs/TROUBLESHOOTING.md#connection-problems)** — устранение проблем подключения к Qdrant
- **[Поиск не возвращает результаты](./docs/TROUBLESHOOTING.md#search-returns-no-results)** — отладка пустых результатов поиска

## Лицензия

Apache 2.0