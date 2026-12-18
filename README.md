# bookify-lyrics-syncer

Отдельный HTTP-сервис для Bookify: получает книгу из Audiobookshelf, извлекает текст
из EPUB, транскрибирует аудио и возвращает JSON с пословными таймингами в абсолютном
времени книги.

Сервис только читает Audiobookshelf: он не вызывает `/play`, не создаёт сессии и не
изменяет прогресс, закладки или метаданные книги. Bookify общается с ним по HTTP/JSON
с версией `/v1`; UI и интеграция в Bookify находятся в отдельном репозитории.

Для передачи сервиса в проект Bookify и проверки совместимости см.
[INTEGRATION.md](INTEGRATION.md).

## Быстрый старт

Требуются Docker и доступ к Audiobookshelf с EPUB и аудио.

```bash
cp .env.example .env
```

Заполните `.env`. Ключ синкера можно сгенерировать так:

```bash
openssl rand -hex 32
```

Обязательные параметры: `ABS_URL`, `ABS_API_KEY` (отдельный ключ Audiobookshelf с
доступом на чтение) и `BOOKIFY_SYNCER_API_KEY` (ключ, который вводится в Bookify).
Запуск:

```bash
docker compose up -d --build
docker compose logs -f lyrics-syncer
curl -s http://127.0.0.1:8787/health
```

Ожидаемый ответ healthcheck:

```json
{"status":"ok","version":"0.1.0"}
```

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `ABS_URL` | — (обязательна) | URL Audiobookshelf, видимый из контейнера |
| `ABS_API_KEY` | — (обязательна) | Ключ Audiobookshelf на чтение |
| `BOOKIFY_SYNCER_API_KEY` | — (обязательна) | Ключ доступа к API синкера |
| `WHISPER_MODEL` | `small` | Модель faster-whisper |
| `WHISPER_DEVICE` | `cpu` | `cpu`, `cuda` или `auto` (GPU при наличии, иначе CPU) |
| `WHISPER_COMPUTE_TYPE` | `int8` | Тип вычислений CTranslate2 |
| `WHISPER_MODEL_DIR` | `/data/models` | Каталог кэша моделей |
| `WHISPER_LANGUAGE` | пусто | Язык по умолчанию; пусто — автоопределение |
| `DATA_DIR` | `/data` | Временные файлы, задачи, результаты, кэш |
| `PORT` | `8787` | Порт HTTP API внутри контейнера |
| `MAX_CONCURRENT_JOBS` | `1` | Число одновременно обрабатываемых задач |
| `ASR_CHUNK_SECONDS` | `900` | Размер куска длинного аудиотрека для ASR (60–3600 секунд) |

`ABS_URL` должен быть доступен **из контейнера**. Не используйте `localhost`: внутри
Docker это адрес самого синкера. Для Audiobookshelf на хосте Docker Desktop обычно
подходит `http://host.docker.internal:13378`. В Linux Compose добавьте сервису:

```yaml
extra_hosts:
  - "host.docker.internal:host-gateway"
```

Либо укажите LAN-адрес или имя сервиса Audiobookshelf в общей Docker-сети.
`ABS_API_KEY` и ключ синкера — разные ключи; ключ Audiobookshelf не передаётся из
Bookify.

## Том данных и права

В compose подключён bind-mount `./data:/data`. Это **volume** с моделями, временными
файлами, состоянием задач, результатами, кэшем и ASR-чекпоинтами; он должен переживать
перезапуск контейнера (том `/data`). Контейнер работает не от root, пользователем `appuser`
(UID 1000). На Linux при использовании bind-mount выдайте UID 1000 права на каталог:

```bash
mkdir -p data && sudo chown -R 1000:1000 data
```

На Windows Docker Desktop обычно сам управляет правами bind-mount. Альтернатива —
named volume.

### Чекпоинты транскрибации

После каждого успешно обработанного трека ASR-слова сохраняются в `/data/asr`. Это
защищает многочасовые книги от потери результата, если сбой произошёл на финальном
выравнивании, при сборке результата или при перезапуске контейнера. При новом запросе
с `force: false` уже расшифрованные треки переиспользуются, остальные дозаписываются.
Ключ чекпоинта зависит от аудиотреков, языка, модели и настроек вычислений, но не от
глав EPUB: изменение глав не требует повторной транскрибации. `force: true` очищает
чекпоинты этого запуска и выполняет транскрибацию заново.

Если книга пришла одним длинным аудиофайлом (например, 12 часов), он режется на
куски по `ASR_CHUNK_SECONDS` перед передачей в faster-whisper. Это нужно потому, что
faster-whisper декодирует весь переданный файл в память до первого сегмента;
целиком 12-часовой файл занимает гигабайты и не даёт прогресса. Куски
транскрибируются последовательно, после каждого сохраняется чекпоинт, а при
повторном запуске готовые куски переиспользуются.

`track=N/M` в логах — это количество **аудиотреков**, а не глав EPUB. Главы книги
применяются на финальном `aligning`; в логах отдельно выводится `chapters=...`.

## Модели Whisper и офлайн-режим

Модель загружается лениво при первой задаче; `health` доступен до загрузки модели.
Первый запуск требует сеть до источника модели и места на томе. `WHISPER_MODEL_DIR`
передаётся в `WhisperModel(..., download_root=...)`, поэтому модель сохраняется в
томе и не скачивается повторно.

Для офлайн-окружения заранее положите модель в каталог `WHISPER_MODEL_DIR` (например,
скопируйте кэш нужной модели в `/data/models`) и задайте `WHISPER_MODEL` равным
локальному имени модели. Подробности — в документации faster-whisper.

## API

Все `/v1/*` требуют `Authorization: Bearer <BOOKIFY_SYNCER_API_KEY>`. `/health`
доступен без авторизации. Ответы — UTF-8 JSON; ошибки имеют форму:

```json
{"error":{"code":"INVALID_REQUEST","message":"Invalid request"}}
```

### `POST /v1/jobs`

Создаёт задачу или возвращает активную задачу той же книги:

```bash
curl -s -X POST http://127.0.0.1:8787/v1/jobs \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"libraryItemId":"li_abc123","force":false,"language":"ru"}'
```

Ответ `202`: `jobId`, `libraryItemId`, `status`, `deduplicated`. Новый запрос получает
`queued`; при наличии активной задачи возвращается она же с `deduplicated: true`.
Повторный запрос по книге не создаёт вторую параллельную задачу. `force: true`
игнорирует готовый кэш результата и ASR-чекпоинты этого запуска (транскрибация
идёт заново), но не дублирует активную задачу. `force: false` использует готовый
кэш, а при его отсутствии может продолжить транскрибацию с сохранённых треков.

### `GET /v1/jobs/{jobId}`

Возвращает `status`, `progress` (`0..1` или `null`), `error` (`null` или
`{"code","message"}`), `createdAt`, `updatedAt`. Статусы: `queued`, `fetching`,
`parsing`, `transcribing`, `aligning`, `done`, `failed`, `cancelled`.

### `GET /v1/jobs/{jobId}/result`

После `done` отдаёт JSON `booklyrics` с `Content-Type: application/json; charset=utf-8`:

```bash
curl -s http://127.0.0.1:8787/v1/jobs/$JOB_ID/result \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY" > booklyrics.json
```

До завершения — `409 RESULT_NOT_READY`. Результат хранится локально и не зависит от
доступности Audiobookshelf в момент скачивания. Тайминги абсолютные (от начала книги),
`w` берутся из EPUB, ASR нужен только для временных меток.

### `DELETE /v1/jobs/{jobId}`

Запрашивает отмену (`204`). Отмена кооперативная: worker проверяет её между треками
и сегментами. Завершённая задача остаётся без изменений. Неизвестный `jobId` — `404`.

Основные коды ошибок: `UNAUTHORIZED`, `JOB_NOT_FOUND`, `RESULT_NOT_READY`,
`INVALID_REQUEST`; в задаче также возможны `ITEM_NOT_FOUND`, `ABS_UNAUTHORIZED`,
`ABS_UNAVAILABLE`, `NO_EPUB`, `EPUB_PARSE_FAILED`, `NO_AUDIO`, `DOWNLOAD_FAILED`,
`TRANSCRIPTION_FAILED`, `ALIGNMENT_FAILED`, `CANCELLED`, `INTERRUPTED`,
`INTERNAL_ERROR`.

## Логи и прогресс

Сервис пишет жизненный цикл задач и прогресс в stdout, поэтому его видно через:

```bash
docker compose logs -f lyrics-syncer
```

Пример строк:

```text
2026-12-18T03:00:00+0000 INFO job=<uuid> item=<li> created force=False language=None
2026-12-18T03:00:01+0000 INFO job=<uuid> item=<li> stage=parsing progress=n/a
2026-12-18T03:00:02+0000 INFO job=<uuid> item=<li> transcribing tracks=1 chapters=120 duration=12h06m50s model=small language=ru
2026-12-18T03:00:03+0000 INFO job=<uuid> item=<li> preparing track=1/1 duration=12h06m50s
2026-12-18T03:00:17+0000 INFO job=<uuid> item=<li> downloading [##########..........] 50.0% bytes=347.7 MB total=695.4 MB track=1/1
2026-12-18T03:00:32+0000 INFO job=<uuid> item=<li> downloaded track=1/1 bytes=695.4 MB
2026-12-18T03:00:33+0000 INFO job=<uuid> item=<li> preparing chunk=1/49 track=1/1 start=0s duration=15m00s
2026-12-18T03:00:34+0000 INFO loading Whisper model model=small device=cuda compute_type=float16
2026-12-18T03:00:38+0000 INFO Whisper model loaded model=small device=cuda
2026-12-18T03:01:00+0000 INFO job=<uuid> item=<li> transcribing [#########...........] 44.0% progress=0.440 track=1/1 chunk=1/49
2026-12-18T04:23:00+0000 INFO job=<uuid> item=<li> transcription_complete tracks=1 reused_tracks=0 reused_chunks=0 elapsed=1h22m58s
2026-12-18T04:23:01+0000 INFO job=<uuid> item=<li> done elapsed=1h23m00s words=235871
```

Стадии `fetching`, `parsing`, `transcribing`, `aligning` и завершение логируются
всегда. Перед каждым треком пишется `preparing track`, скачивание аудио сопровождается
байтами и процентом (если ABS сообщает `Content-Length`), после скачивания — размер
файла, а модель Whisper отдельно логирует `loading`/`loaded` с устройством и compute
type. Прогресс обновляется не чаще чем раз в 10 секунд или при изменении на 5
процентов; в строке есть ASCII-полоса, процент, значение `progress` и номер трека.
Для ASR-чекпоинтов выводится число повторно использованных треков и кусков. Длинные
треки режутся на куски по `ASR_CHUNK_SECONDS`, и прогресс идёт по `chunk=N/M`, а не
только по `track=1/1`.
При ошибке, отмене или `INTERRUPTED` пишется итоговая причина без текста книги,
аудио и секретов. Формат API и результата не меняется. Во время polling-запросов
статуса дополнительных строк прогресса нет.

## Проверка

```bash
pip install -r requirements-dev.txt
pytest -q -m "not integration"
pytest -q
```

`tests/test_integration.py` помечен `integration` и требует запущенный синкер,
реальный Audiobookshelf и короткую книгу с EPUB и аудио:

```powershell
$env:SYNCER_URL = "http://127.0.0.1:8787"
$env:BOOKIFY_SYNCER_API_KEY = "<syncer-key>"
$env:TEST_LIBRARY_ITEM_ID = "<abs-library-item-id>"
pytest -q tests/test_integration.py -m integration
```

Медленная проверка масштабирования выравнивания запускается отдельно:
`RUN_PERF_TESTS=1 pytest -q tests/test_aligner_performance.py`.

## GPU

По умолчанию используется CPU/`int8`: `docker compose up -d --build`. Этот режим не
требует NVIDIA и подходит для любых ПК, где работает Docker.

Для NVIDIA GPU есть отдельный compose-override [docker-compose.gpu.yml](docker-compose.gpu.yml):

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

Он:

- собирает GPU-вариант образа (`lyrics-bookify-lyrics-syncer:gpu`) с cuBLAS/cuDNN;
- пробрасывает GPU в контейнер (`gpus: all`);
- выставляет `WHISPER_DEVICE=auto` и `WHISPER_COMPUTE_TYPE=float16`.

В режиме `auto` сервис проверяет доступность CUDA. Если GPU виден контейнеру —
используется CUDA; если нет — автоматически выполняется откат на CPU, а
GPU-специфичный `float16` заменяется на поддерживаемый CPU-тип. Явный
`WHISPER_DEVICE=cuda` без доступного GPU также откатывается на CPU с предупреждением
в логе. Вернуться на CPU-контейнер: `docker compose up -d --build` без второго файла.

Требования для NVIDIA-режима:

- видеокарта NVIDIA с драйвером, поддерживающим CUDA 12.3 (драйвер 545+);
- Docker Desktop с WSL2 GPU support на Windows или NVIDIA Container Toolkit на Linux;
- достаточно VRAM под выбранную модель: `small` обычно помещается в 4 ГБ, `medium` и
  `large-v3` могут не поместиться;
- архитектура образа — Linux amd64. На macOS/Apple Silicon CUDA недоступен, остаётся
  CPU-режим.

GPU-образ тяжелее CPU-образа, поэтому он собирается только при использовании
override-файла. Пересоздание контейнера прервёт активную задачу; на время обработки
лучше не переключать режим.

## Ограничения первой версии

- Только Audiobookshelf в режиме чтения; загрузка файлов из Bookify и upload-режим не
  поддерживаются.
- Только незащищённый EPUB; PDF, MOBI, AZW3, TXT, CBZ и DRM-EPUB не поддерживаются.
- Только текст, из которого можно извлечь слова; языки без пробелов поддерживаются по
  возможности.
- Один экземпляр сервиса, in-process очередь; внешняя БД/Redis и несколько
  Uvicorn-процессов не используются.
- Нет WebSocket/SSE: прогресс передаётся polling-запросами.
- Нет веб-UI, ролей и OAuth; наружу должен смотреть локальный порт или TLS reverse
  proxy.
- Диаризация, перевод, озвучка и синхронизация с читалкой по CFI не входят в задачу.
  GPU-режим опционален; обязательной GPU-поддержки нет.

## Безопасность

Ключи не коммитятся и не логируются; `.env` и `data` исключены из git и Docker-контекста.
Файловые URL с fallback `token=` не попадают в логи, а ключи не отправляются на чужие
домены. Проверяйте URL и не публикуйте порт в интернет.
