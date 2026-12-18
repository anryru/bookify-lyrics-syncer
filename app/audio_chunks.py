from __future__ import annotations

import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AudioChunk:
    index: int
    start: float
    duration: float


def plan_audio_chunks(duration: float, chunk_seconds: int) -> list[AudioChunk]:
    """Split one audio track into bounded, ordered transcription chunks."""

    if chunk_seconds <= 0:
        raise ValueError("chunk_seconds must be positive")
    total = float(duration)
    if not math.isfinite(total) or total <= 0:
        return []

    chunks: list[AudioChunk] = []
    start = 0.0
    index = 0
    while start < total - 1e-9:
        length = min(float(chunk_seconds), total - start)
        chunks.append(
            AudioChunk(
                index=index,
                start=start,
                duration=length,
            )
        )
        start += length
        index += 1
    return chunks


def extract_audio_chunk(
    source: Path,
    destination: Path,
    *,
    start: float,
    duration: float,
) -> Path:
    """Decode only one bounded chunk of a track with ffmpeg.

    faster-whisper's ``decode_audio`` loads a whole file into memory before it
    emits the first segment.  Feeding it a small WAV chunk keeps memory bounded
    and lets the pipeline report progress and checkpoint completed chunks.
    """

    executable = shutil.which("ffmpeg")
    if executable is None:
        raise RuntimeError("ffmpeg is not installed")

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            executable,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            str(float(start)),
            "-t",
            str(float(duration)),
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
            str(destination),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return destination
