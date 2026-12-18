# Bookify Lyrics Syncer

[English](README.md) | **Русский**

Сервис для Bookify, который готовит синхронизированные субтитры для аудиокниг из
Audiobookshelf. Он берёт текст из EPUB, распознаёт речь в аудио и возвращает Bookify
пословные тайминги, привязанные к началу книги.

Сервис работает в Docker и не имеет собственного веб-интерфейса: запустите его один
раз, подключите к Bookify и дальше пользуйтесь генерацией из Bookify. Audiobookshelf
используется только для чтения: сервис не меняет прогресс, закладки, метаданные или
состояние прослушивания.

## Требования

- Docker Desktop для Windows/macOS или Docker Engine с Compose для Linux.
- Audiobookshelf с книгой, у которой есть **незащищённый EPUB** и аудио.
- Bookify, настроенный на этот сервис.
- Для GPU-режима — видеокарта NVIDIA и подходящий драйвер.

Для работы нужны только `docker-compose.yml`, `.env` и локальная папка `data`, куда
сервис складывает модели, результаты и чекпоинты. Исходный код рядом не нужен: сервис
запускается из готового образа. Отдельная база данных и Redis не нужны.

## Быстрый старт

### 1. Создайте папку и скачайте файлы

Клонировать репозиторий не нужно: достаточно трёх файлов в одной папке.

- [docker-compose.yml](https://github.com/anryru/bookify-lyrics-syncer/blob/main/docker-compose.yml);
- [docker-compose.gpu.yml](https://github.com/anryru/bookify-lyrics-syncer/blob/main/docker-compose.gpu.yml) — нужен только для NVIDIA GPU;
- [.env.example](https://github.com/anryru/bookify-lyrics-syncer/blob/main/.env.example) — сохраните как `.env`.

На страницах GitHub файл можно скачать кнопкой **Raw**. Или выполните команды.

Windows (PowerShell):

```powershell
New-Item -ItemType Directory -Force bookify-lyrics-syncer | Out-Null
Set-Location bookify-lyrics-syncer
Invoke-WebRequest https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/docker-compose.yml -OutFile docker-compose.yml
Invoke-WebRequest https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/docker-compose.gpu.yml -OutFile docker-compose.gpu.yml
Invoke-WebRequest https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/.env.example -OutFile .env
notepad .env
```

Linux/macOS:

```bash
mkdir -p bookify-lyrics-syncer && cd bookify-lyrics-syncer
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/docker-compose.yml
curl -fsSL -o docker-compose.gpu.yml https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/docker-compose.gpu.yml
curl -fsSL -o .env https://raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/.env.example
nano .env
```

Если репозиторий уже склонирован, эти файлы уже лежат в его корне — скачивать их не
нужно, достаточно открыть `.env` в редакторе.

### 2. Заполните `.env`

Заполните три обязательных параметра:

```env
ABS_URL=http://host.docker.internal:13378
ABS_API_KEY=<ключ Audiobookshelf для чтения>
BOOKIFY_SYNCER_API_KEY=<длинный случайный ключ для Bookify>
```

Остальные параметры можно оставить по умолчанию.

- `ABS_URL` — адрес Audiobookshelf. Если Audiobookshelf установлен на этом же
  компьютере с Docker Desktop, используйте `http://host.docker.internal:13378`.
  Для Audiobookshelf на другом устройстве укажите его LAN-адрес. Адрес `localhost`
  здесь не подходит: внутри контейнера это будет сам сервис.
- `ABS_API_KEY` — отдельный ключ Audiobookshelf с правом чтения. Не используйте
  административный ключ и не передавайте этот ключ в Bookify.
- `BOOKIFY_SYNCER_API_KEY` — ключ, который вы потом введёте в Bookify. Это не ключ
  Audiobookshelf. Его можно сгенерировать, например, командой
  `openssl rand -hex 32` или любым криптостойким генератором.

`.env` не должен попадать в git и не должен публиковаться в интернете. Имена файлов
не меняйте: `docker compose` ищет `docker-compose.yml`, `docker-compose.gpu.yml` и
`.env` по этим именам.

### 3. Запустите сервис

Готовые образы опубликованы в GitHub Container Registry, собирать их локально не
нужно: `ghcr.io/anryru/bookify-lyrics-syncer:1.0` для CPU и
`ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu` для NVIDIA GPU. Docker скачает нужный
образ при первом запуске.

Без NVIDIA GPU (обычный CPU-режим):

```bash
docker compose up -d
```

С NVIDIA GPU:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Используйте один из двух вариантов, а не оба одновременно. Первый запуск может
занять несколько минут: скачивается образ, а при первой задаче — модель Whisper.
CUDA-библиотеки уже входят в GPU-образ.

### 4. Проверьте, что сервис жив

Откройте в браузере:

```text
http://127.0.0.1:8787/health
```

Ожидаемый ответ:

```json
{"status":"ok","version":"0.1.0"}
```

Веб-интерфейса нет — это нормально. Всё управление идёт через Bookify.

### 5. Подключите Bookify

В настройках Bookify укажите адрес синкера `http://127.0.0.1:8787` и ключ
`BOOKIFY_SYNCER_API_KEY` из `.env`. После этого запускайте генерацию lyrics из
Bookify.

Если Bookify установлен на другом устройстве, `127.0.0.1` будет означать само это
устройство. Порт сервиса по умолчанию опубликован только на локальном интерфейсе
хоста; для доступа по сети потребуется безопасная схема (TLS reverse proxy или
доверенная частная сеть). Не открывайте порт напрямую в интернет.

Bookify не передаёт в сервис свой ключ Audiobookshelf: синкер использует собственный
`ABS_API_KEY`. Bookify и синкер должны видеть один и тот же Audiobookshelf.

## Как это работает

1. Bookify создаёт задачу для книги по её `libraryItemId` и ждёт результат.
2. Сервис находит книгу в Audiobookshelf, скачивает EPUB и аудио.
3. Текст EPUB разбивается на слова; аудио распознаётся локальной моделью Whisper.
4. Слова EPUB сопоставляются с временными метками ASR, после чего получившиеся главы
   возвращаются Bookify как JSON с абсолютными временами от начала книги.
5. Bookify сохраняет результат и использует тайминги для подсветки слов.

Сервис не загружает файлы в Audiobookshelf и не создаёт там сессии прослушивания.
Аудио и модели обрабатываются на вашем компьютере; нужен только доступ к
Audiobookshelf. Исходный аудиофайл и EPUB скачиваются во временный каталог и после
завершения задачи удаляются.

## Настройки `.env`

Обязательные параметры описаны выше. Остальные нужны для тонкой настройки:

| Параметр | По умолчанию | Назначение |
|---|---|---|
| `WHISPER_MODEL` | `small` | Модель распознавания: `tiny`, `base`, `small`, `medium`, `large-v3` |
| `WHISPER_LANGUAGE` | пусто | Язык по умолчанию; пусто — автоопределение |
| `WHISPER_DEVICE` | `cpu` | `cpu`, `cuda` или `auto`; GPU-команда сама выставляет `auto` |
| `WHISPER_COMPUTE_TYPE` | `int8` | Тип вычислений; GPU-команда выставляет `float16` |
| `MAX_CONCURRENT_JOBS` | `1` | Сколько книг обрабатывать одновременно |
| `ASR_CHUNK_SECONDS` | `900` | Размер куска длинного аудио для распознавания |
| `PORT` | `8787` | Локальный HTTP-порт |
| `DATA_DIR` | `/data` | Каталог данных внутри контейнера |

Обычному пользователю достаточно `WHISPER_MODEL`, `WHISPER_LANGUAGE` и выбора
CPU/GPU. Остальные параметры можно оставить по умолчанию.

Модель загружается при первой задаче, а не при старте контейнера. Первый запуск
требует интернет для скачивания модели. `WHISPER_MODEL_DIR` по умолчанию указывает на
`/data/models`, поэтому модель сохраняется в `data` и при следующих запусках не
скачивается заново.

Более мощная модель (`medium`, `large-v3`) обычно точнее, но требует больше GPU/CPU и
памяти. Для 4 ГБ VRAM используйте `small`; для CPU-режима `small` может быть заметно
медленным. После смены модели старые ASR-чекпоинты не переиспользуются: книга будет
распознана заново.

Если нужен полностью офлайн-режим, один раз запустите распознавание с интернетом,
чтобы модель попала в `data/models`, либо заранее положите кэш модели в этот каталог и
задайте `WHISPER_MODEL` равным её локальному имени. При изменении `.env` простого
`docker restart` недостаточно — контейнер нужно пересоздать командой из раздела
«Обновление».

## Процесс и логи

Прогресс виден в логах контейнера:

```bash
docker logs -f bookify-lyrics-syncer
```

Во время книги в логах видны стадии `fetching`, `parsing`, `transcribing`,
`aligning`, скачивание аудио, загрузка модели и процент распознавания. Пример:

```text
job=<id> item=<id> created force=False language=None
job=<id> item=<id> stage=parsing progress=n/a
job=<id> item=<id> transcribing tracks=1 chapters=120 duration=12h06m50s model=small language=ru
job=<id> item=<id> preparing track=1/1 duration=12h06m50s
job=<id> item=<id> downloading [##########..........] 50.0% bytes=347.7 MB total=695.4 MB track=1/1
job=<id> item=<id> downloaded track=1/1 bytes=695.4 MB
job=<id> item=<id> preparing chunk=1/49 track=1/1 start=0s duration=15m00s
loading Whisper model model=small device=cuda compute_type=float16
Whisper model loaded model=small device=cuda
job=<id> item=<id> transcribing [#########...........] 44.0% progress=0.440 track=1/1 chunk=1/49
job=<id> item=<id> done elapsed=... words=...
```

`track=1/1` означает количество **аудиотреков**, а не глав EPUB. Если у книги один
12-часовой аудиофайл и 120 глав в EPUB, в логах будет `tracks=1 chapters=120`.
Главы применяются на этапе `aligning`; сервис сначала распознаёт весь аудиотрек.

Длинный аудиотрек автоматически режется на куски по `ASR_CHUNK_SECONDS` (по умолчанию
15 минут). После каждого куска сохраняется ASR-чекпоинт. Это защищает многочасовую
книгу от потери работы: если контейнер перезапустить или задача прервётся, при
следующем запуске готовые куски будут переиспользованы. Принудительная перегенерация
(если она есть в Bookify) запускает распознавание заново.

Если контейнер перезапустили во время активной задачи, она получает статус
`INTERRUPTED`. Запустите книгу в Bookify ещё раз; полностью завершённые треки и куски
не придётся обрабатывать заново. Незавершённый кусок будет распознан с начала.

## GPU-режим

GPU не обязателен: сервис полностью работает на CPU. GPU-режим ускоряет распознавание
и включается отдельной командой:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Что нужно для NVIDIA:

- видеокарта NVIDIA и драйвер, поддерживающий CUDA 12.3 (обычно драйвер 545 или
  новее);
- Docker Desktop с поддержкой WSL2 GPU на Windows или NVIDIA Container Toolkit на
  Linux;
- достаточно VRAM под выбранную модель: `small` обычно помещается в 4 ГБ, `medium`
  и `large-v3` могут не поместиться.

GPU-образ `ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu` содержит cuBLAS/cuDNN;
GPU-команда подключает его, пробрасывает GPU в контейнер и выставляет
`WHISPER_DEVICE=auto` и `WHISPER_COMPUTE_TYPE=float16`. В режиме `auto` сервис сам проверяет, виден ли GPU;
если нет, он откатывается на CPU. Явный `WHISPER_DEVICE=cuda` без доступного GPU
также приводит к откату на CPU с предупреждением в логе.

Если в логах нет строки `Using NVIDIA CUDA for Whisper`, проверьте драйвер и
пересоздание контейнера GPU-командой. После GPU-запуска можно вернуться на CPU:

```bash
docker compose up -d
```

На macOS/Apple Silicon CUDA недоступен; используйте CPU-режим. GPU-образ тяжелее
CPU-образа, поэтому собирается только при использовании `docker-compose.gpu.yml`.

## Данные и обслуживание

В `docker-compose.yml` каталог `./data` подключён как том `/data`. В нём хранятся:

- модели Whisper;
- задачи и их состояние;
- результаты;
- кэш;
- ASR-чекпоинты.

Этот каталог должен переживать перезапуск контейнера. Не удаляйте его, если не хотите
сбросить модель, кэш и историю задач. Для резервной копии достаточно сохранить
`data/`. Для полного сброса остановите контейнер, удалите `data/` и запустите сервис
заново: модель скачается снова.

На Linux контейнер работает от пользователя с UID 1000. Если используете bind-mount
`./data`, выдайте права:

```bash
mkdir -p data
sudo chown -R 1000:1000 data
```

На Windows Docker Desktop обычно управляет правами сам. Следите за свободным местом
на диске: модели, аудио и промежуточные файлы занимают место, особенно у длинных книг.

Остановить сервис:

```bash
docker compose down
```

Для GPU-варианта добавьте оба файла compose. Данные в `data/` при остановке не
удаляются.

## Обновление

Ссылки на актуальные compose-файлы — в разделе «Быстрый старт». Замените ими файлы в
своей папке или выполните `git pull`, если репозиторий склонирован, затем:

```bash
docker compose pull
docker compose up -d
```

Для GPU-варианта:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml pull
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Обновление также пересоздаёт контейнер. После изменения `.env` нужна та же команда:
`docker restart` не перечитывает `env_file`.

## Диагностика

- **Контейнер не запускается или unhealthy.** Выполните
  `docker ps -a --filter name=bookify-lyrics-syncer` и
  `docker logs bookify-lyrics-syncer`. Проверьте, что заполнены все обязательные
  параметры `.env`, а `ABS_URL` доступен из контейнера.
- **`401 UNAUTHORIZED`.** Ключ в Bookify не совпадает с `BOOKIFY_SYNCER_API_KEY` из
  `.env`.
- **`NO_EPUB`.** У книги нет EPUB или формат/защита не поддерживаются. Сервис не
  работает с PDF, MOBI, AZW3, TXT, CBZ и DRM-EPUB.
- **`NO_AUDIO`.** В книге нет аудиотреков.
- **`ABS_UNAUTHORIZED`.** Неверный `ABS_API_KEY` или у ключа нет доступа к книге.
- **`ABS_UNAVAILABLE` / `ITEM_NOT_FOUND`.** Проверьте `ABS_URL`, доступность
  Audiobookshelf и правильность `libraryItemId`.
- **GPU не используется.** Смотрите строки `Using NVIDIA CUDA for Whisper` и
  `Whisper model loaded` в логах; проверьте, что контейнер создан GPU-командой.
- **Книга прервалась после перезапуска контейнера.** Задача стала `INTERRUPTED`.
  Запустите её заново без принудительной очистки: готовые треки и куски будут
  использованы.
- **Не хватает места на диске.** После аварийно прерванных задач в `data/tmp` могут
  остаться временные аудиофайлы. Их можно удалить при остановленном сервисе, если
  соответствующие задачи уже не выполняются.

## Ограничения

- Только Audiobookshelf в режиме чтения: загрузка файлов из Bookify и upload-режим не
  поддерживаются.
- Только незащищённый EPUB. PDF, MOBI, AZW3, TXT, CBZ и DRM-EPUB не поддерживаются.
- Нет встроенного веб-интерфейса, ролей и OAuth; управление идёт через Bookify.
- Один экземпляр сервиса и одна встроенная очередь задач; внешняя БД/Redis не
  используется.
- Прогресс передаётся Bookify опросом статуса; WebSocket/SSE не используется.
- Нет диаризации, перевода, озвучки и синхронизации с читалкой по CFI.
- Порт по умолчанию доступен только на localhost. Для внешнего доступа нужен TLS
  reverse proxy или доверенная частная сеть.

## Безопасность

- `.env` и `data/` исключены из git и Docker-контекста. Не коммитьте их и не
  пересылайте `ABS_API_KEY`/`BOOKIFY_SYNCER_API_KEY` в открытых чатах.
- Ключи не пишутся в логи приложения; fallback-URL с `token=` не логируются.
- Не публикуйте порт `8787` в интернет без TLS и ограничения доступа.
- Сервис обращается к Audiobookshelf только на чтение.

## Для разработчиков

Образы собираются workflow `.github/workflows/docker-publish.yml` при пуше тега
(`1.0`, `v1.0.0` и т. п.). CPU-образ получает тег `<тег>`, GPU-образ — `<тег>-gpu`.
Локально их можно собрать командами `docker build -t bookify-lyrics-syncer:dev .` и
`docker build --build-arg INSTALL_CUDA=1 -t bookify-lyrics-syncer:dev-gpu .`.

Технические детали, карта тестов и инструкции по запуску проверок находятся в
[tests/README.md](tests/README.md).
