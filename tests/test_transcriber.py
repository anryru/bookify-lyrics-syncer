from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.errors import AppError
from app.transcriber import WhisperTranscriber, resolve_whisper_runtime


class FakeModel:
    def __init__(
        self,
        segments,
        *,
        language: str | None = "ru",
        fail_times: int = 0,
    ) -> None:
        self.segments = segments
        self.language = language
        self.fail_times = fail_times
        self.calls: list[tuple[Path, str | None, object]] = []

    def transcribe(
        self,
        audio,
        *,
        language=None,
        word_timestamps=False,
        **_kwargs,
    ):
        self.calls.append((Path(audio), language, word_timestamps))
        if len(self.calls) <= self.fail_times:
            raise RuntimeError("fake decoding failure")
        info = SimpleNamespace(language=self.language)
        # Keep generators lazy: errors must surface while the transcriber
        # iterates segments, not merely when transcribe() is called.
        return iter(self.segments), info


def _word(text: str, start: float, end: float):
    return SimpleNamespace(word=text, start=start, end=end)


def _segment(end: float, *words):
    return SimpleNamespace(words=list(words), end=end)


def _transcriber(settings, model, **kwargs):
    factory_calls = {"count": 0}

    def factory():
        factory_calls["count"] += 1
        return model

    transcriber = WhisperTranscriber(settings, model_factory=factory, **kwargs)
    return transcriber, factory_calls


def _audio(tmp_path) -> Path:
    path = tmp_path / "track.audio"
    path.write_bytes(b"fake audio bytes")
    return path


def test_model_is_loaded_lazily_and_reused(make_settings, tmp_path):
    model = FakeModel([_segment(1.0, _word(" Привет ", 0.1, 0.5))])
    transcriber, factory_calls = _transcriber(make_settings(), model)

    assert factory_calls["count"] == 0

    path = _audio(tmp_path)
    first = transcriber.transcribe_track(path, language="ru", duration=1.0)
    second = transcriber.transcribe_track(path, language="ru", duration=1.0)

    assert factory_calls["count"] == 1
    assert len(model.calls) == 2
    assert first.language == "ru"
    assert second.language == "ru"


def test_words_are_stripped_and_times_are_shifted_by_offset(
    make_settings, tmp_path
):
    model = FakeModel(
        [
            _segment(
                2.0,
                _word(" Привет ", 0.1, 0.4),
                _word("   ", 0.4, 0.5),
                _word("мир!", 0.6, 1.0),
            )
        ],
        language="ru",
    )
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language="ru", start_offset=10.0, duration=2.0
    )

    assert [(word.w, word.s, word.e) for word in result.words] == [
        ("Привет", pytest.approx(10.1), pytest.approx(10.4)),
        ("мир!", pytest.approx(10.6), pytest.approx(11.0)),
    ]
    assert model.calls[0][2] is True


def test_word_timestamps_are_requested_and_audio_is_fully_iterated(
    make_settings, tmp_path
):
    def segments():
        yield _segment(1.0, _word("a", 0.1, 0.5))
        yield _segment(2.0, _word("b", 1.1, 1.5))

    model = FakeModel(segments())
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language="ru", duration=2.0
    )

    assert [word.w for word in result.words] == ["a", "b"]
    assert model.calls[0][2] is True


def test_progress_is_reported_by_processed_audio(make_settings, tmp_path):
    model = FakeModel(
        [
            _segment(2.0, _word("a", 0.1, 2.0)),
            _segment(5.0, _word("b", 2.1, 5.0)),
        ]
    )
    transcriber, _ = _transcriber(make_settings(), model)
    progress: list[float] = []

    transcriber.transcribe_track(
        _audio(tmp_path),
        language="ru",
        duration=10.0,
        on_progress=progress.append,
    )

    assert progress
    assert all(0.0 <= value <= 1.0 for value in progress)
    assert progress == sorted(progress)
    assert progress[-1] == pytest.approx(0.5)


def test_language_from_model_info_is_returned_for_autodetect(
    make_settings, tmp_path
):
    model = FakeModel([_segment(1.0, _word("hallo", 0.1, 0.5))], language="de")
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language=None, duration=1.0
    )

    assert result.language == "de"
    assert model.calls[0][1] is None


def test_unsupported_language_falls_back_to_autodetect(
    make_settings, tmp_path
):
    model = FakeModel([_segment(1.0, _word("hallo", 0.1, 0.5))], language="de")
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language="und", duration=1.0
    )

    assert result.language == "de"
    assert model.calls[0][1] is None


def test_requested_language_wins_over_detected_language(make_settings, tmp_path):
    model = FakeModel([_segment(1.0, _word("привет", 0.1, 0.5))], language="en")
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language="ru", duration=1.0
    )

    assert result.language == "ru"
    assert model.calls[0][1] == "ru"


def test_no_segments_returns_empty_words_with_language(make_settings, tmp_path):
    model = FakeModel([], language="fr")
    transcriber, _ = _transcriber(make_settings(), model)

    result = transcriber.transcribe_track(
        _audio(tmp_path), language=None, duration=1.0
    )

    assert result.words == []
    assert result.language == "fr"


def test_initialization_is_thread_safe(make_settings, tmp_path):
    model = FakeModel([_segment(1.0, _word("a", 0.1, 0.5))])
    calls = {"count": 0}
    lock = threading.Lock()

    def factory():
        with lock:
            calls["count"] += 1
        time.sleep(0.05)
        return model

    transcriber = WhisperTranscriber(
        make_settings(), model_factory=factory
    )
    path = _audio(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attributes = list(
            pool.map(
                lambda _: transcriber.transcribe_track(
                    path, language="ru", duration=1.0
                ),
                range(2),
            )
        )

    assert calls["count"] == 1
    assert len(attributes) == 2
    assert len(model.calls) == 2


def test_auto_runtime_uses_cuda_when_available(
    make_settings, monkeypatch
):
    import ctranslate2

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(
        ctranslate2,
        "get_supported_compute_types",
        lambda device: (
            {"float16", "int8_float16", "int8"}
            if device == "cuda"
            else {"int8"}
        ),
    )
    settings = make_settings(
        whisper_device="auto", whisper_compute_type="float16"
    )

    assert resolve_whisper_runtime(settings) == ("cuda", "float16")


def test_auto_runtime_falls_back_to_cpu(make_settings, monkeypatch, caplog):
    import ctranslate2

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    monkeypatch.setattr(
        ctranslate2,
        "get_supported_compute_types",
        lambda device: {"int8", "float32"} if device == "cpu" else set(),
    )
    settings = make_settings(
        whisper_device="auto", whisper_compute_type="float16"
    )

    assert resolve_whisper_runtime(settings) == ("cpu", "int8")


def test_explicit_cuda_without_gpu_falls_back_with_warning(
    make_settings, monkeypatch, caplog
):
    import ctranslate2

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    monkeypatch.setattr(
        ctranslate2,
        "get_supported_compute_types",
        lambda device: {"int8"} if device == "cpu" else set(),
    )
    settings = make_settings(
        whisper_device="cuda", whisper_compute_type="float16"
    )
    with caplog.at_level("WARNING"):
        runtime = resolve_whisper_runtime(settings)

    assert runtime == ("cpu", "int8")
    assert "falling back to CPU" in caplog.text


def test_default_model_factory_passes_settings(
    make_settings, tmp_path, monkeypatch
):
    import faster_whisper

    import app.transcriber as transcriber_module

    created: list[dict] = []

    class FakeWhisperModel:
        def __init__(
            self,
            model_size_or_path=None,
            device=None,
            compute_type=None,
            download_root=None,
            *_args,
            **_kwargs,
        ):
            created.append(
                {
                    "model_size_or_path": model_size_or_path,
                    "device": device,
                    "compute_type": compute_type,
                    "download_root": download_root,
                }
            )

        def transcribe(self, _audio, **_kwargs):
            return iter([]), SimpleNamespace(language="ru")

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    if hasattr(transcriber_module, "WhisperModel"):
        monkeypatch.setattr(
            transcriber_module, "WhisperModel", FakeWhisperModel
        )

    settings = make_settings(
        whisper_model="tiny",
        whisper_device="cpu",
        whisper_compute_type="int8",
    )
    transcriber = WhisperTranscriber(settings)

    transcriber.transcribe_track(
        _audio(tmp_path), language="ru", duration=1.0
    )

    assert created == [
        {
            "model_size_or_path": "tiny",
            "device": "cpu",
            "compute_type": "int8",
            "download_root": settings.whisper_model_dir,
        }
    ]


def test_model_load_is_logged(make_settings, tmp_path, monkeypatch, caplog):
    import faster_whisper

    class FakeWhisperModel:
        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, _audio, **_kwargs):
            return iter([]), SimpleNamespace(language="ru")

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    settings = make_settings(
        whisper_model="tiny",
        whisper_device="cpu",
        whisper_compute_type="int8",
    )
    logger = logging.getLogger("test.model.load")
    logger.setLevel(logging.INFO)
    logger.propagate = True
    transcriber = WhisperTranscriber(settings, logger=logger)
    caplog.set_level(logging.INFO, logger="test.model.load")

    transcriber.transcribe_track(
        _audio(tmp_path), language="ru", duration=1.0
    )

    assert "loading Whisper model model=tiny device=cpu" in caplog.text
    assert "Whisper model loaded model=tiny device=cpu" in caplog.text


def test_model_initialization_failure_is_transcription_failed(make_settings, tmp_path):
    def factory():
        raise RuntimeError("model download failed")

    transcriber = WhisperTranscriber(make_settings(), model_factory=factory)

    with pytest.raises(AppError) as exc_info:
        transcriber.transcribe_track(
            _audio(tmp_path), language="ru", duration=1.0
        )

    assert exc_info.value.code == "TRANSCRIPTION_FAILED"


def test_decoding_error_during_iteration_is_transcription_failed(
    make_settings, tmp_path
):
    def segments():
        yield _segment(1.0, _word("a", 0.1, 0.5))
        raise RuntimeError("decode failure after first segment")

    model = FakeModel(segments())
    fallback_calls: list[tuple[Path, Path]] = []

    def fallback(source: Path, target: Path) -> Path:
        fallback_calls.append((source, target))
        raise RuntimeError("ffmpeg also failed")

    transcriber, _ = _transcriber(
        make_settings(), model, fallback_decoder=fallback
    )

    with pytest.raises(AppError) as exc_info:
        transcriber.transcribe_track(
            _audio(tmp_path), language="ru", duration=2.0
        )

    assert exc_info.value.code == "TRANSCRIPTION_FAILED"
    assert fallback_calls


def test_fallback_decoder_is_used_and_retried(make_settings, tmp_path):
    model = FakeModel(
        [_segment(1.0, _word("a", 0.1, 0.5))],
        fail_times=1,
    )
    fallback_calls: list[tuple[Path, Path]] = []

    def fallback(source: Path, target: Path) -> Path:
        fallback_calls.append((source, target))
        target.write_bytes(b"RIFF fake wav")
        return target

    transcriber, _ = _transcriber(
        make_settings(), model, fallback_decoder=fallback
    )
    path = _audio(tmp_path)

    result = transcriber.transcribe_track(path, language="ru", duration=2.0)

    assert [word.w for word in result.words] == ["a"]
    assert len(fallback_calls) == 1
    source, target = fallback_calls[0]
    assert source == path
    assert target.suffix == ".wav"
    assert len(model.calls) == 2
    assert model.calls[1][0] == target


def test_fallback_decoder_is_not_used_on_success(make_settings, tmp_path):
    model = FakeModel([_segment(1.0, _word("a", 0.1, 0.5))])
    fallback_calls: list[tuple[Path, Path]] = []

    def fallback(source: Path, target: Path) -> Path:
        fallback_calls.append((source, target))
        return target

    transcriber, _ = _transcriber(
        make_settings(), model, fallback_decoder=fallback
    )

    transcriber.transcribe_track(
        _audio(tmp_path), language="ru", duration=1.0
    )

    assert fallback_calls == []


def test_cancellation_before_start_does_not_load_model(make_settings, tmp_path):
    model = FakeModel([_segment(1.0, _word("a", 0.1, 0.5))])
    factory_calls = {"count": 0}

    def factory():
        factory_calls["count"] += 1
        return model

    transcriber = WhisperTranscriber(
        make_settings(), model_factory=factory
    )
    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(AppError) as exc_info:
        transcriber.transcribe_track(
            _audio(tmp_path),
            language="ru",
            duration=1.0,
            cancel_event=cancel_event,
        )

    assert exc_info.value.code == "CANCELLED"
    assert factory_calls["count"] == 0


def test_cancellation_between_segments_is_cooperative(make_settings, tmp_path):
    model = FakeModel(
        [
            _segment(1.0, _word("a", 0.1, 0.5)),
            _segment(2.0, _word("b", 1.1, 1.5)),
        ]
    )
    transcriber, _ = _transcriber(make_settings(), model)
    cancel_event = threading.Event()

    def on_progress(_value):
        cancel_event.set()

    with pytest.raises(AppError) as exc_info:
        transcriber.transcribe_track(
            _audio(tmp_path),
            language="ru",
            duration=2.0,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    assert exc_info.value.code == "CANCELLED"
    assert len(model.calls) == 1


def test_model_error_is_mapped_to_transcription_failed(make_settings, tmp_path):
    model = FakeModel([], fail_times=100)

    def fallback(source: Path, target: Path) -> Path:
        raise RuntimeError("conversion failed")

    transcriber, _ = _transcriber(
        make_settings(), model, fallback_decoder=fallback
    )

    with pytest.raises(AppError) as exc_info:
        transcriber.transcribe_track(
            _audio(tmp_path), language="ru", duration=1.0
        )

    assert exc_info.value.code == "TRANSCRIPTION_FAILED"
    assert len(model.calls) >= 1
