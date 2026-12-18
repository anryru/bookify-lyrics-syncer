# Bookify Lyrics Syncer

**English** | [Русский](README.ru.md)

A service for Bookify that generates synchronized subtitles for audiobooks from
Audiobookshelf. It takes text from an EPUB, recognizes speech in the audio, and
returns word-level timings to Bookify, anchored to the start of the book.

The service runs in Docker and has no web UI of its own: start it once, connect it
to Bookify, and after that use generation from Bookify. Audiobookshelf is used
read-only: the service does not modify progress, bookmarks, metadata, or listening
state.

## Requirements

- Docker Desktop for Windows/macOS or Docker Engine with Compose for Linux.
- Audiobookshelf with a book that has an **unencrypted EPUB** and audio.
- Bookify configured to use this service.
- For GPU mode, an NVIDIA graphics card and a suitable driver.

Only the Compose files, `.env`, and a local `data` folder are needed. The service runs
from a prebuilt image, so the source code is not required next to them. The `data`
folder stores models, results, and checkpoints. No separate database or Redis is
needed.

## Quick start

### 1. Create a folder and download the files

Cloning the repository is not required: three files in one folder are enough.

- [docker-compose.yml](https://github.com/anryru/bookify-lyrics-syncer/blob/main/docker-compose.yml);
- [docker-compose.gpu.yml](https://github.com/anryru/bookify-lyrics-syncer/blob/main/docker-compose.gpu.yml) — needed only for NVIDIA GPUs;
- [.env.example](https://github.com/anryru/bookify-lyrics-syncer/blob/main/.env.example) — save it as `.env`.

On GitHub, use the **Raw** button to download a file. Or run the commands below.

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

If you have already cloned the repository, these files are already in its root; no
download is needed, just open `.env` in an editor.

### 2. Fill in `.env`

Fill in the three required parameters:

```env
ABS_URL=http://host.docker.internal:13378
ABS_API_KEY=<Audiobookshelf read-only API key>
BOOKIFY_SYNCER_API_KEY=<long random key for Bookify>
```

The other parameters can be left at their defaults.

- `ABS_URL` — the Audiobookshelf address. If Audiobookshelf is installed on the same
  computer with Docker Desktop, use `http://host.docker.internal:13378`. For
  Audiobookshelf on another device, specify its LAN address. `localhost` won't work
  here: inside the container it refers to the service itself.
- `ABS_API_KEY` — a separate Audiobookshelf key with read permission. Do not use an
  admin key and do not pass this key to Bookify.
- `BOOKIFY_SYNCER_API_KEY` — the key you will later enter in Bookify. This is not the
  Audiobookshelf key. You can generate it, for example, with
  `openssl rand -hex 32` or any cryptographically secure generator.

`.env` must not be committed to git and must not be published online. Do not rename
the files: `docker compose` looks for `docker-compose.yml`, `docker-compose.gpu.yml`,
and `.env` by these names.

### 3. Start the service

Prebuilt images are published to GitHub Container Registry, so there is no need to
build locally: `ghcr.io/anryru/bookify-lyrics-syncer:1.0` for CPU and
`ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu` for NVIDIA GPUs. Docker downloads the
required image on first start.

Without an NVIDIA GPU (normal CPU mode):

```bash
docker compose up -d
```

With an NVIDIA GPU:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Use one of the two options, not both at once. The first launch may take several
minutes: the image is downloaded and, on the first job, the Whisper model is
downloaded. The CUDA libraries are already included in the GPU image.

### 4. Check that the service is alive

Open in your browser:

```text
http://127.0.0.1:8787/health
```

Expected response:

```json
{"status":"ok","version":"0.1.0"}
```

There is no web UI — this is normal. Everything is controlled through Bookify.

### 5. Connect Bookify

In Bookify settings, specify the syncer address `http://127.0.0.1:8787` and the
`BOOKIFY_SYNCER_API_KEY` from `.env`. After that, start lyrics generation from
Bookify.

If Bookify is installed on another device, `127.0.0.1` will refer to that device
itself. The service port is published on the host's local interface only by default;
network access requires a secure scheme (a TLS reverse proxy or a trusted private
network). Do not expose the port directly to the internet.

Bookify does not pass its Audiobookshelf key to the service: the syncer uses its own
`ABS_API_KEY`. Bookify and the syncer must see the same Audiobookshelf.

## How it works

1. Bookify creates a job for a book by its `libraryItemId` and waits for the result.
2. The service finds the book in Audiobookshelf, downloads the EPUB and audio.
3. The EPUB text is split into words; the audio is recognized by a local Whisper
   model.
4. EPUB words are matched against ASR timestamps, after which the resulting chapters
   are returned to Bookify as JSON with absolute times from the start of the book.
5. Bookify saves the result and uses the timings for word highlighting.

The service does not upload files to Audiobookshelf and does not create listening
sessions there. Audio and models are processed on your computer; only access to
Audiobookshelf is needed. The original audio file and EPUB are downloaded to a
temporary directory and deleted after the job completes.

## `.env` settings

The required parameters are described above. The rest are for fine-tuning:

| Parameter | Default | Purpose |
|---|---|---|
| `WHISPER_MODEL` | `small` | Recognition model: `tiny`, `base`, `small`, `medium`, `large-v3` |
| `WHISPER_LANGUAGE` | empty | Default language; empty — auto-detect |
| `WHISPER_DEVICE` | `cpu` | `cpu`, `cuda`, or `auto`; the GPU command sets `auto` itself |
| `WHISPER_COMPUTE_TYPE` | `int8` | Compute type; the GPU command sets `float16` |
| `MAX_CONCURRENT_JOBS` | `1` | How many books to process simultaneously |
| `ASR_CHUNK_SECONDS` | `900` | Chunk size for long audio recognition |
| `PORT` | `8787` | Local HTTP port |
| `DATA_DIR` | `/data` | Data directory inside the container |

A regular user only needs `WHISPER_MODEL`, `WHISPER_LANGUAGE`, and the CPU/GPU
choice. The other parameters can be left at their defaults.

The model is loaded on the first job, not at container startup. The first run
requires internet access to download the model. `WHISPER_MODEL_DIR` defaults to
`/data/models`, so the model is stored in `data` and is not downloaded again on
subsequent runs.

A more powerful model (`medium`, `large-v3`) is usually more accurate but requires
more GPU/CPU and memory. For 4 GB of VRAM, use `small`; in CPU mode, `small` can be
noticeably slow. After changing the model, old ASR checkpoints are not reused: the
book will be recognized again.

If you need a fully offline mode, run recognition once with internet access so the
model lands in `data/models`, or place the model cache in that directory beforehand
and set `WHISPER_MODEL` to its local name. After changing `.env`, a simple
`docker restart` is not enough — the container must be recreated with the command
from the "Updating" section.

## Progress and logs

Progress is visible in the container logs:

```bash
docker logs -f bookify-lyrics-syncer
```

During a book, the logs show the stages `fetching`, `parsing`, `transcribing`,
`aligning`, audio downloads, model loading, and the recognition percentage. Example:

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

`track=1/1` means the number of **audio tracks**, not EPUB chapters. If a book has one
12-hour audio file and 120 chapters in the EPUB, the logs will show
`tracks=1 chapters=120`. Chapters are applied at the `aligning` stage; the service
first recognizes the entire audio track.

Long audio tracks are automatically split into chunks of `ASR_CHUNK_SECONDS`
(15 minutes by default). After each chunk, an ASR checkpoint is saved. This protects a
multi-hour book from losing work: if the container is restarted or the job is
interrupted, finished chunks will be reused on the next run. Forced regeneration (if
Bookify has it) starts recognition from scratch.

If the container is restarted during an active job, it gets the `INTERRUPTED` status.
Start the book in Bookify again; fully completed tracks and chunks won't need to be
processed again. The unfinished chunk will be recognized from the beginning.

## GPU mode

A GPU is not required: the service works fully on CPU. GPU mode speeds up recognition
and is enabled with a separate command:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

What you need for NVIDIA:

- an NVIDIA graphics card and a driver supporting CUDA 12.3 (usually driver 545 or
  newer);
- Docker Desktop with WSL2 GPU support on Windows, or NVIDIA Container Toolkit on
  Linux;
- enough VRAM for the chosen model: `small` usually fits in 4 GB, `medium` and
  `large-v3` may not fit.

The GPU image `ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu` includes cuBLAS/cuDNN;
the GPU command uses it, passes the GPU into the container, and sets
`WHISPER_DEVICE=auto` and `WHISPER_COMPUTE_TYPE=float16`. In `auto` mode the service checks whether a GPU is
visible; if not, it falls back to CPU. An explicit `WHISPER_DEVICE=cuda` without an
available GPU also falls back to CPU with a warning in the log.

If the logs do not contain the line `Using NVIDIA CUDA for Whisper`, check the driver
and that the container was recreated with the GPU command. After a GPU run, you can
return to CPU:

```bash
docker compose up -d
```

CUDA is not available on macOS/Apple Silicon; use CPU mode. The GPU image is larger
than the CPU image, so it is built only when using `docker-compose.gpu.yml`.

## Data and maintenance

In `docker-compose.yml`, the `./data` directory is mounted as the `/data` volume. It
stores:

- Whisper models;
- jobs and their state;
- results;
- cache;
- ASR checkpoints.

This directory must survive container restarts. Do not delete it unless you want to
reset the model, cache, and job history. For a backup, it is enough to save `data/`.
For a full reset, stop the container, delete `data/`, and start the service again:
the model will be downloaded again.

On Linux, the container runs as a user with UID 1000. If you use the `./data`
bind-mount, grant permissions:

```bash
mkdir -p data
sudo chown -R 1000:1000 data
```

On Windows, Docker Desktop usually manages permissions itself. Watch free disk space:
models, audio, and intermediate files take up space, especially for long books.

Stop the service:

```bash
docker compose down
```

For the GPU variant, add both compose files. Data in `data/` is not deleted on stop.

## Updating

The current Compose files are linked in the "Quick start" section. Replace the files
in your folder with them (or run `git pull` if you cloned the repository), then:

```bash
docker compose pull
docker compose up -d
```

For the GPU variant:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml pull
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

Updating also recreates the container. After changing `.env`, the same command is
needed: `docker restart` does not re-read `env_file`.

## Troubleshooting

- **The container does not start or is unhealthy.** Run
  `docker ps -a --filter name=bookify-lyrics-syncer` and
  `docker logs bookify-lyrics-syncer`. Check that all required `.env` parameters are
  set and that `ABS_URL` is reachable from inside the container.
- **`401 UNAUTHORIZED`.** The key in Bookify does not match `BOOKIFY_SYNCER_API_KEY`
  from `.env`.
- **`NO_EPUB`.** The book has no EPUB or the format/protection is not supported. The
  service does not work with PDF, MOBI, AZW3, TXT, CBZ, and DRM-EPUB.
- **`NO_AUDIO`.** The book has no audio tracks.
- **`ABS_UNAUTHORIZED`.** Wrong `ABS_API_KEY` or the key has no access to the book.
- **`ABS_UNAVAILABLE` / `ITEM_NOT_FOUND`.** Check `ABS_URL`, Audiobookshelf
  availability, and the correctness of `libraryItemId`.
- **GPU is not used.** Look for the `Using NVIDIA CUDA for Whisper` and
  `Whisper model loaded` lines in the logs; check that the container was created with
  the GPU command.
- **The book was interrupted after a container restart.** The job became
  `INTERRUPTED`. Start it again without forced cleaning: finished tracks and chunks
  will be used.
- **Not enough disk space.** After aborted jobs, temporary audio files may remain in
  `data/tmp`. They can be deleted while the service is stopped if the corresponding
  jobs are no longer running.

## Limitations

- Audiobookshelf read-only only: uploading files from Bookify and upload mode are not
  supported.
- Unencrypted EPUB only. PDF, MOBI, AZW3, TXT, CBZ, and DRM-EPUB are not supported.
- No built-in web UI, roles, or OAuth; control is through Bookify.
- One service instance and one built-in job queue; no external DB/Redis is used.
- Progress is reported to Bookify by polling status; no WebSocket/SSE is used.
- No diarization, translation, voiceover, or reader synchronization via CFI.
- The default port is available on localhost only. External access requires a TLS
  reverse proxy or a trusted private network.

## Security

- `.env` and `data/` are excluded from git and the Docker context. Do not commit them
  or share `ABS_API_KEY`/`BOOKIFY_SYNCER_API_KEY` in public chats.
- Keys are not written to application logs; fallback URLs with `token=` are not
  logged.
- Do not expose port `8787` to the internet without TLS and access restrictions.
- The service accesses Audiobookshelf read-only only.

## For developers

Images are built by the `.github/workflows/docker-publish.yml` workflow when a tag is
pushed (`1.0`, `v1.0.0`, etc.). The CPU image gets the tag `<tag>`, and the GPU image
gets `<tag>-gpu`. To build locally, run `docker build -t bookify-lyrics-syncer:dev .`
and `docker build --build-arg INSTALL_CUDA=1 -t bookify-lyrics-syncer:dev-gpu .`.

Technical details, a test map, and instructions for running checks are in
[tests/README.md](tests/README.md).
