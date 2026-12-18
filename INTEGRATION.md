# Передача сервиса в проект Bookify

Этот документ — краткое руководство для команды Bookify, которая будет проверять
совместимость со своим клиентом. Сервис самостоятельный: Bookify не импортирует его
код, а общается с ним по HTTP.

## 1. Что уже запущено

На момент передачи на машине владельца работает Docker-контейнер:

- контейнер: `bookify-lyrics-syncer`;
- образ: `lyrics-bookify-lyrics-syncer:latest`;
- адрес: `http://127.0.0.1:8787`;
- порт опубликован только на loopback-интерфейс хоста;
- healthcheck: `GET /health` → `200 {"status":"ok","version":"0.1.0"}`.

Если тестирование идёт с другой машины, этот адрес недоступен. Нужно либо поднять
свой экземпляр из репозитория, либо отдельно настроить безопасный доступ (TLS reverse
proxy или доверенная приватная сеть). Публиковать порт в интернет без TLS нельзя.

Ключ синкера `BOOKIFY_SYNCER_API_KEY` лежит только в локальном `.env` владельца и
не входит в git. Для тестов его нужно передать отдельным защищённым каналом. Ключ
Audiobookshelf из Bookify в синкер не передаётся: синкер использует свой
`ABS_API_KEY`. Если тестирование идёт на общей машине, запросите у владельца именно
ключ синкера; ABS-ключ для доступа к самому сервису не нужен.

## 2. Запуск собственной копии

Требуются Docker Desktop (или Docker Engine + Compose) и доступ к Audiobookshelf.
Репозиторий приватный: у принимающей стороны должен быть доступ к нему на GitHub,
либо архив с кодом от владельца.

```bash
git clone https://github.com/anryru/bookify-lyrics-syncer.git
cd bookify-lyrics-syncer
cp .env.example .env
```

Заполните `.env`:

```env
ABS_URL=https://your-abs.example
ABS_API_KEY=<отдельный ABS API key на чтение>
BOOKIFY_SYNCER_API_KEY=<новый ключ для Bookify>
WHISPER_MODEL=small
WHISPER_DEVICE=cpu
WHISPER_COMPUTE_TYPE=int8
```

Ключ синкера можно сгенерировать командой `openssl rand -hex 32` или любым
криптостойким генератором. Не используйте в качестве него ABS-ключ.

```bash
docker compose up -d --build
docker compose logs -f lyrics-syncer
curl -s http://127.0.0.1:8787/health
```

`ABS_URL` должен быть доступен **из контейнера**. Для ABS на том же хосте в Docker
Desktop обычно используется `http://host.docker.internal:13378`. В Linux Compose
нужен `extra_hosts` с `host.docker.internal:host-gateway` либо LAN-адрес/имя сервиса
ABS.

Если у тестирующего есть NVIDIA GPU, используйте GPU-override:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

Он включает `WHISPER_DEVICE=auto`: при доступном GPU используется CUDA, иначе сервис
автоматически работает на CPU. Для CPU-тестирования достаточно обычного
`docker compose up -d --build`.

Остановка: `docker compose down`. Данные остаются в bind-mount `./data` (модели,
задачи, результаты, кэш, ASR-чекпоинты). Для чистого окружения остановите контейнер и
удалите `./data`.

## 3. Минимальный сценарий

Все `/v1/*` требуют `Authorization: Bearer <BOOKIFY_SYNCER_API_KEY>`. `/health`
открыт без авторизации.

### Создать задачу

```bash
curl -s -X POST http://127.0.0.1:8787/v1/jobs \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"libraryItemId":"li_abc123","force":false,"language":"ru"}'
```

Ответ `202`:

```json
{
  "jobId": "c5d1c2e8-6b9c-4c4a-9f4d-1a2b3c4d5e6f",
  "libraryItemId": "li_abc123",
  "status": "queued",
  "deduplicated": false
}
```

`libraryItemId` — ID книги в Audiobookshelf, а не имя файла. `force` и `language`
необязательны. Если по книге уже идёт задача, вернётся она же с
`deduplicated: true`.

### Опрашивать статус

```bash
curl -s http://127.0.0.1:8787/v1/jobs/$JOB_ID \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY"
```

Статусы: `queued`, `fetching`, `parsing`, `transcribing`, `aligning`, `done`,
`failed`, `cancelled`. `progress` — число `0..1` или `null`; клиент не должен
полагаться на его точность или монотонность между стадиями.

Для `failed`/`cancelled` в поле `error` будет объект `{"code","message"}`.

### Забрать результат

```bash
curl -s http://127.0.0.1:8787/v1/jobs/$JOB_ID/result \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY" \
  -o booklyrics.json
```

До `done` вернётся `409 RESULT_NOT_READY`. После `done` ответ имеет
`Content-Type: application/json; charset=utf-8` и содержит `booklyrics` JSON.

### PowerShell-вариант

```powershell
$base = "http://127.0.0.1:8787"
$headers = @{ Authorization = "Bearer $env:BOOKIFY_SYNCER_API_KEY" }

$job = Invoke-RestMethod -Method Post -Uri "$base/v1/jobs" `
  -Headers $headers -ContentType "application/json" `
  -Body (@{ libraryItemId = "li_abc123"; language = "ru" } | ConvertTo-Json)

do {
    $status = Invoke-RestMethod -Uri "$base/v1/jobs/$($job.jobId)" -Headers $headers
    Start-Sleep -Seconds 2
} while ($status.status -notin @("done", "failed", "cancelled"))

if ($status.status -ne "done") {
    throw "Job $($job.jobId): $($status.error.code) — $($status.error.message)"
}

Invoke-WebRequest -UseBasicParsing -Uri "$base/v1/jobs/$($job.jobId)/result" `
  -Headers $headers -OutFile "booklyrics.json"
```

### Отменить задачу

```bash
curl -s -X DELETE http://127.0.0.1:8787/v1/jobs/$JOB_ID \
  -H "Authorization: Bearer $BOOKIFY_SYNCER_API_KEY" -i
```

Успешная отмена — `204`. Отмена кооперативная: worker проверяет её между треками и
сегментами, поэтому статус может некоторое время оставаться активным. Отмена уже
завершённой задачи — no-op. Неизвестный `jobId` — `404`.

## 4. Контракт для Bookify

- Храните `BOOKIFY_SYNCER_API_KEY` в main-процессе/`electron-store`, не в
  renderer/localStorage.
- Передавайте в синкер только `libraryItemId`.
- Опрашивайте статус раз в 2–5 секунд; при долгой задаче интервал можно увеличить.
- Сохраняйте `jobId` по `libraryItemId` и продолжайте опрос после перезапуска
  Bookify.
- Результат сохраняйте отдельно от ручных lyrics, например
  `${bookLyricsPath}/${libraryItemId}.booklyrics.json`.
- Считайте времена абсолютными секундами от начала книги: они совпадают с
  `currentTime` плеера Bookify.
- `w` — оригинальные токены EPUB; пунктуация может быть прикреплена к слову.
  Разделяйте слова пробелом при сборке текста.
- Игнорируйте неизвестные поля результата и проверяйте типы.
- Ручные LRC/JSON/TXT и старый формат `lines` должны продолжать работать.

Формат результата:

```json
{
  "version": "1.0",
  "libraryItemId": "li_abc123",
  "language": "ru",
  "generatedAt": "2026-12-17T02:00:00Z",
  "chapters": [
    {
      "chapterId": 0,
      "chapterTitle": "Глава 1",
      "start": 0.0,
      "end": 2520.0,
      "words": [
        {"w": "Он", "s": 0.5, "e": 0.8},
        {"w": "пришёл", "s": 0.8, "e": 1.2}
      ]
    }
  ]
}
```

JSON Schema лежит в [tests/fixtures/booklyrics-1.0.schema.json](tests/fixtures/booklyrics-1.0.schema.json).
Схема не проверяет часть инвариантов (порядок глав, `s <= e`, границы слов и т.п.) —
их проверяет сам сервис и должен учитывать потребитель.

### Совместимость и поведение API

- `POST /v1/jobs` возвращает `202` и `queued`; кэш проверяется worker'ом, поэтому
  клиент должен опрашивать статус, а не ожидать `done` сразу из POST.
- Повторный POST по той же книге во время активной задачи возвращает существующий
  `jobId` с `deduplicated: true`; `force` не создаёт дубль.
- `force: true` перегенерирует результат, игнорируя готовый кэш и ASR-чекпоинты
  (транскрибация идёт заново). `force: false` при отсутствии готового результата
  продолжает транскрибацию с уже сохранённых треков.
- стадии и прогресс дополнительно видны в логах: `docker compose logs -f lyrics-syncer`.
- Результат после `done` хранится локально и не зависит от доступности ABS.
- `DELETE` неизвестного `jobId` — `404 JOB_NOT_FOUND`.
- Concurrent jobs по умолчанию: `MAX_CONCURRENT_JOBS=1`.
- Ошибки API: `UNAUTHORIZED`, `JOB_NOT_FOUND`, `RESULT_NOT_READY`,
  `INVALID_REQUEST`; ошибки задачи: `ITEM_NOT_FOUND`, `ABS_UNAUTHORIZED`,
  `ABS_UNAVAILABLE`, `NO_EPUB`, `EPUB_PARSE_FAILED`, `NO_AUDIO`,
  `DOWNLOAD_FAILED`, `TRANSCRIPTION_FAILED`, `ALIGNMENT_FAILED`, `CANCELLED`,
  `INTERRUPTED`, `INTERNAL_ERROR`.
- Ошибки возвращаются как `{"error":{"code":"...","message":"..."}}`.
- Секреты не должны попадать в логи, URL, сообщения ошибок и git. Файловые URL с
  fallback `token=` не логируются.

## 5. Что проверить в Bookify

1. Авторизация: `/health` без ключа; все `/v1/*` без/с неверным ключом — `401`.
2. Создание задачи, ответ `202`, `deduplicated=false`.
3. Повторный POST во время активной задачи — тот же `jobId`, `deduplicated=true`.
4. Статусы и прогресс в UI; кнопка отмены; ошибки с кодами и понятным текстом.
5. Результат до `done` — `409`; после — `200` и правильный `Content-Type`.
6. Сохранение и загрузка `booklyrics.json`; старые LRC/JSON/TXT не сломаны.
7. Подсветка слов и seek по слову; абсолютные времена не сбрасываются на границах
   глав/треков.
8. Кириллица и `ё` не превращаются в `?`/mojibake.
9. Закрытие и повторный запуск Bookify: незавершённая задача продолжает опрашиваться
   (сервис переживает перезапуск контейнера, активные задачи → `INTERRUPTED`).
10. Книга без EPUB, PDF/MOBI, без аудио, неверный `libraryItemId`, недоступный ABS —
    предсказуемые ошибки без падения клиента и без порчи текущих lyrics.
11. Клиент не отправляет в синкер ABS-токен и не изменяет ABS.
12. `force=false` использует актуальный кэш и ASR-чекпоинты; `force=true` перегенерирует
    результат и заново запускает транскрибацию.

## 6. Тестовые данные и ограничения

Для полноценного успешного прогона нужна книга с **незащищённым EPUB** и аудио.
PDF, MOBI, AZW3, TXT, CBZ и DRM-EPUB не поддерживаются.

В ABS владельца сейчас 181 аудиокнига, но EPUB есть только у двух:

- «Крещение огнем» — около 12 часов;
- «Кровь и железо» — около 21 часа.

Обе слишком длинные для комфортного полного E2E-прогона. Для проверки успешного
`done` и реального результата лучше добавить в **свой** ABS короткую тестовую книгу
(например, рассказ на 5–15 минут) с EPUB и аудио. Длинные книги подходят для
проверки:

- создания задачи;
- получения item из ABS;
- скачивания и разбора EPUB;
- статусов `fetching` / `parsing`;
- отмены и повторного запуска.

Скорость CPU-транскрибации ориентировочная: 10-часовая книга на `small` может
занимать десятки минут; `tiny`/`base` быстрее, но менее точны. `WHISPER_LANGUAGE`
можно оставить пустым для автоопределения. Язык задачи имеет приоритет над
метаданными ABS и EPUB.

Первая версия не поддерживает: загрузку файлов из Bookify, PDF/MOBI/DRM, веб-UI,
WebSocket/SSE, несколько ABS-серверов, диаризацию, перевод и синхронизацию с
читалкой по CFI.

## 7. Тесты репозитория

```bash
pip install -r requirements-dev.txt
pytest -q -m "not integration"
pytest -q
```

- `tests/test_integration.py` — реальный ABS, запускается с маркером `integration` и
  требует `SYNCER_URL`, `BOOKIFY_SYNCER_API_KEY`, `TEST_LIBRARY_ITEM_ID`.
- `tests/test_aligner_performance.py` — отдельный бенчмарк, включается
  `RUN_PERF_TESTS=1`.
- `tests/README.md` содержит карту тестов и зафиксированные интерфейсы.

Интеграционный тест на полной книге лучше запускать на короткой книге из отдельной
тестовой библиотеки ABS, а не на рабочей библиотеке владельца.

## 8. Диагностика

```bash
docker compose logs -f lyrics-syncer
curl -s http://127.0.0.1:8787/health
```

- `401 UNAUTHORIZED` — неверный/отсутствующий `BOOKIFY_SYNCER_API_KEY`.
- `NO_EPUB` — у книги нет EPUB или формат не поддерживается.
- `NO_AUDIO` — у книги нет аудиотреков.
- `ITEM_NOT_FOUND` — неверный `libraryItemId` или ABS не видит книгу.
- `ABS_UNAUTHORIZED` — неверный `ABS_API_KEY`.
- `ABS_UNAVAILABLE` — проверьте `ABS_URL` из контейнера и доступность ABS.
- `TRANSCRIPTION_FAILED` — проверьте место на томе, сеть для загрузки модели и логи.
- `INTERRUPTED` — контейнер перезапустили во время активной задачи; POST повторится
  как новая задача.

Перед передачей ключей проверьте, что `.env`, `data/` и `.venv/` не добавлены в git.
