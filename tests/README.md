# Тесты `bookify-lyrics-syncer`

Тесты были написаны до реализации (TDD). Приложение, Docker-файлы и README уже
реализованы под этот контракт. Локальный прогон даёт 290 passed и 2 skipped:
интеграционный тест без реального ABS и performance-тест без явного включения.

## Как запускать

```bash
pip install -r requirements-dev.txt
pytest -q -m "not integration"
pytest -q
```

Медленный бенчмарк выравнивания:

```bash
RUN_PERF_TESTS=1 pytest -q tests/test_aligner_performance.py
```

Интеграционный smoke на реальной книге ABS:

```powershell
$env:SYNCER_URL = "http://127.0.0.1:8787"
$env:BOOKIFY_SYNCER_API_KEY = "<syncer-key>"
$env:TEST_LIBRARY_ITEM_ID = "<abs-library-item-id>"
pytest -q tests/test_integration.py -m integration
```

Для интеграционного теста нужны реальный Audiobookshelf, скачанная модель Whisper и
доступ к книге с EPUB и аудио. Ключи не должны попадать в репозиторий.

## Зависимости тестов

Кроме runtime-зависимостей приложения (`fastapi`, `uvicorn`, `pydantic`,
`pydantic-settings`, `httpx`, `faster-whisper`, `lxml`/`beautifulsoup4`), тестам нужны:

- `pytest`;
- `jsonschema` и `rfc3339-validator` — проверка `booklyrics-1.0.schema.json` с `FormatChecker`;
- `PyYAML` — разбор `docker-compose.yml`.

## Что покрыто

| Файл | Этап/область |
|---|---|
| `test_config.py` | переменные окружения, дефолты, fail-fast, секреты в repr, `WHISPER_DEVICE=auto`, `ASR_CHUNK_SECONDS` |
| `test_api_contract.py` | `/health`, `/v1`, Bearer, 422, 404, 409, 500, envelope |
| `test_jobs.py` | job store, дедупликация, воркеры, отмена, ошибки, restart, результаты |
| `test_cache.py` | отпечаток кэша, инвалидация, сохранение между экземплярами |
| `test_abs_client.py` | чтение ABS, auth/fallback token, redirects, лимиты, ошибки, callback прогресса скачивания |
| `test_epub_parser.py` | EPUB2/3, spine, токенизация, DRM, nav/cover, язык |
| `test_aligner.py` | нормализация, якоря, интерполяция, главы, абсолютные времена и ремонт неупорядоченных ASR-таймингов |
| `test_asr_store.py` | ASR-чекпоинты по трекам и кускам: fingerprint, переиспользование, очистка |
| `test_audio_chunks.py` | разбиение длинного аудио на куски и вызов ffmpeg для bounded extraction |
| `test_pipeline_chunking.py` | chunked-транскрибация длинного трека, resume по кускам, язык и логи |
| `test_result_validation.py` | инварианты вне JSON Schema и проверка самой схемы |
| `test_transcriber.py` | lazy-модель, слова, offsets, прогресс, отмена, fallback, ошибки, выбор CPU/GPU, auto-fallback, логи загрузки модели |
| `test_pipeline.py` | стадии, язык, кэш, temp-файлы, отмена, ошибки |
| `test_progress_logging.py` | stdout-логгер, throttling, прогресс-бар, lifecycle/ошибки в логах |
| `test_end_to_end_mock.py` | API + реальный pipeline + кэш на моках |
| `test_deployment.py` | Dockerfile, CPU/GPU compose, GPU-зависимости, `.env.example`, README, pinning |
| `test_integration.py` | реальный запуск на ABS, маркер `integration` |
| `test_aligner_performance.py` | масштаб 50 000 слов, маркер `performance` |

## Интерфейсы, которые фиксируют тесты

- `app.config.Settings` — pydantic-settings, секреты через `SecretStr`.
- `app.main.create_app(settings=None, *, runner=None)` и `app.state.job_service`.
- `app.jobs`: `JobRecord`, `JobStore`, `JobService`, метод runner'а `runner(handle)`.
  `JobHandle` даёт `job_id`, `library_item_id`, `force`, `language`, `cancel_event`,
  `set_status()`, `set_progress()`.
- `app.cache.ResultCache(data_dir, *, model, algorithm_version)`.
- `app.asr_store.AsrStore(data_dir, *, model, device, compute_type)` — сохранение
  завершённых треков и кусков, повторное использование ASR после сбоя/перезапуска.
- `app.audio_chunks`: `AudioChunk`, `plan_audio_chunks(duration, chunk_seconds)`,
  `extract_audio_chunk(source, destination, *, start, duration)`.
- `Settings.asr_chunk_seconds` (env `ASR_CHUNK_SECONDS`, default 900, 60–3600).
- `app.abs_client.AbsClient(base_url, api_key, *, transport, retry_delay, max_epub_bytes, max_track_bytes)`.
- `app.epub_parser.extract_epub_words(path) -> (list[EpubWord], language|None)`.
- `app.aligner`: `normalize_token`, `build_book_lyrics`, `validate_book_lyrics`.
- `app.transcriber.resolve_whisper_runtime(settings) -> (device, compute_type)`:
  `auto`/`cuda` выбирают CUDA при наличии GPU, иначе откатываются на CPU.
- `app.transcriber.WhisperTranscriber(settings, *, model_factory, fallback_decoder, logger)`
  с методом `transcribe_track(..., language, start_offset, duration, on_progress, cancel_event)`.
- `app.abs_client.AbsClient.download_track(..., on_progress=(downloaded, total))` —
  необязательный callback для логов скачивания.
- `app.pipeline.Pipeline(settings, abs_client, transcriber, cache, asr_store, logger)`
  с методом `run(handle)`.
- `app.logging_config.configure_logging()` и `get_logger(component)` — отдельный
  stdout-логгер `lyrics_syncer` для консольного прогресса.
- `app.progress`: `format_progress_bar`, `format_duration`, `ProgressThrottle`.
- `app.schemas`: `EpubWord`, `AsrWord`, `AudioChapter`, `TrackInfo`, `EbookInfo`,
  `AbsBook`, `BookLyrics`, `LyricsChapter`, `LyricsWord`, `JobRecord`, `JobError`.
- Результат API `generatedAt` и времена job — ISO 8601 UTC; результат отдаётся как
  `application/json; charset=utf-8` с неэкранированной кириллицей.

## Важные договорённости, зафиксированные тестами

- Новый `POST /v1/jobs` возвращает `queued` и `202`; кэш проверяется worker'ом.
- `DELETE` неизвестной задачи — `404 JOB_NOT_FOUND`; завершённой — `204` no-op.
- Отменённая задача имеет статус `cancelled` и `error.code == "CANCELLED"`.
- Язык: задача → ABS metadata → EPUB → `WHISPER_LANGUAGE` → автоопределение.
- Слова результата всегда берутся из EPUB; ASR-текст в `w` не попадает.
- При отсутствии якорей — `ALIGNMENT_FAILED`; при низком покрытии задача не падает.
- Слова из промежутка между главами относятся к ближайшей главе и зажимаются в неё.
- Отпечаток кэша включает книгу, EPUB, треки, главы, запрошенный/дефолтный язык,
  модель и версию алгоритма.
- ASR-чекпоинты хранятся в `/data/asr`; их ключ включает выбранный язык, треки, модель
  и настройки вычислений, но не файл EPUB и главы. `force=false` переиспользует
  завершённые треки, `force=true` очищает их и запускает транскрибацию заново.
- Неупорядоченные ASR `s`/`e` не отменяют многочасовую задачу: финальная сборка
  ограничивает/выравнивает интервалы слов в границах главы.
- CPU-образ остаётся по умолчанию; GPU-вариант включается
  `docker-compose.gpu.yml` и `WHISPER_DEVICE=auto`. GPU-специфичный `float16` при
  откате на CPU заменяется на `int8`.
- Консольный прогресс пишется в stdout через логгер `lyrics_syncer`, стадии задач
  логируются всегда, прогресс — не чаще 10 секунд или 5 п.п. Скачивание трека
  логируется с байтами/процентом, модель — с `loading`/`loaded` и устройством.
  Секреты и текст книги в лог не попадают; API и формат результата не меняются.
- Длинный аудиотрек режется на куски по `ASR_CHUNK_SECONDS`; каждый кусок
  транскрибируется отдельно и сохраняется в ASR-чекпоинт. `track=N/M` — это
  аудиотреки, а не главы EPUB; количество глав отдельно пишется как `chapters=...`.
