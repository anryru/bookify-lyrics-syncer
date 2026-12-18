from __future__ import annotations

from pathlib import Path

import pytest

from app.audio_chunks import (
    AudioChunk,
    extract_audio_chunk,
    plan_audio_chunks,
)


def test_plan_audio_chunks_splits_long_audio_and_keeps_tail():
    chunks = plan_audio_chunks(3601.0, 900)

    assert chunks == [
        AudioChunk(index=0, start=0.0, duration=900.0),
        AudioChunk(index=1, start=900.0, duration=900.0),
        AudioChunk(index=2, start=1800.0, duration=900.0),
        AudioChunk(index=3, start=2700.0, duration=900.0),
        AudioChunk(index=4, start=3600.0, duration=1.0),
    ]


def test_plan_audio_chunks_does_not_split_short_audio():
    assert plan_audio_chunks(900.0, 900) == [
        AudioChunk(index=0, start=0.0, duration=900.0)
    ]


def test_plan_audio_chunks_returns_no_chunks_for_empty_audio():
    assert plan_audio_chunks(0.0, 900) == []


def test_plan_audio_chunks_rejects_non_positive_chunk_size():
    with pytest.raises(ValueError):
        plan_audio_chunks(60.0, 0)


def test_extract_audio_chunk_invokes_ffmpeg_with_bounded_range(
    monkeypatch, tmp_path
):
    import app.audio_chunks as chunks

    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((list(command), kwargs))
        return None

    monkeypatch.setattr(chunks.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(chunks.subprocess, "run", fake_run)
    destination = tmp_path / "chunk.wav"

    result = extract_audio_chunk(
        Path("source.audio"),
        destination,
        start=900.0,
        duration=600.0,
    )

    assert result == destination
    assert calls
    command, _kwargs = calls[0]
    assert command[0] == "ffmpeg"
    assert command[command.index("-ss") + 1] == "900.0"
    assert command[command.index("-t") + 1] == "600.0"
    assert "-vn" in command
    assert command[-1] == str(destination)


def test_extract_audio_chunk_requires_ffmpeg(monkeypatch, tmp_path):
    import app.audio_chunks as chunks

    monkeypatch.setattr(chunks.shutil, "which", lambda _name: None)

    with pytest.raises(RuntimeError, match="ffmpeg"):
        extract_audio_chunk(
            Path("source.audio"),
            tmp_path / "chunk.wav",
            start=0.0,
            duration=60.0,
        )
