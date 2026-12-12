"""The Cohere Transcribe 2 backend (D-090), against a fake transcribe.cpp.

The runtime and the weights are injected, so these need neither the native library nor a download.
The fake is shaped like ``transcribe_cpp`` 0.6: a ``Model`` with ``device.kind`` and ``session()``,
a session whose ``run`` returns words with ``t0_ms`` / ``t1_ms``, and ``OutputTruncated`` carrying a
``partial_result``. A real-model check lives in ``test_cohere_real.py`` behind ``--run-real-asr``.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from app.config.schema import AsrConfig
from app.services.asr import available_backends, build_backend
from app.services.asr.cohere import (
    DITHER,
    LANGUAGES,
    CohereTranscribeBackend,
    compute_support,
)
from app.services.asr.contract import AsrLoadError
from app.services.asr.registry import build_in_process


class OutputTruncated(Exception):
    def __init__(self, partial):
        super().__init__("truncated")
        self.partial_result = partial


def words(*spans: tuple[str, int, int]) -> SimpleNamespace:
    return SimpleNamespace(
        words=tuple(SimpleNamespace(text=t, t0_ms=a, t1_ms=b) for t, a, b in spans),
        tokens=(),
        language="",
    )


class FakeRuntime:
    """Records every call; ``answer`` is what each ``run`` returns (or raises)."""

    OutputTruncated = OutputTruncated

    def __init__(self, answer=None, kind: str = "vulkan", available=("vulkan",)) -> None:
        self.answer = (
            answer if answer is not None else words(("Hello", 0, 400), (" there.", 450, 900))
        )
        self.kind = kind
        self.available = set(available)
        self.loads: list[tuple[str, str]] = []
        self.runs: list[tuple[np.ndarray, dict]] = []
        self.closed: list[str] = []
        runtime = self

        class Session:
            def run(self, pcm, **kwargs):
                runtime.runs.append((np.array(pcm), kwargs))
                if isinstance(runtime.answer, Exception):
                    raise runtime.answer
                return runtime.answer

            def close(self):
                runtime.closed.append("session")

        class Model:
            def __init__(self, path, backend="auto"):
                runtime.loads.append((path, backend))
                self.device = SimpleNamespace(kind="cpu" if backend == "cpu" else runtime.kind)

            def session(self):
                return Session()

            def close(self):
                runtime.closed.append("model")

        self.Model = Model

    def backend_available(self, name: str) -> bool:
        return name in self.available


def make(
    runtime: FakeRuntime | None = None, **kwargs
) -> tuple[CohereTranscribeBackend, FakeRuntime]:
    runtime = runtime or FakeRuntime()
    fetched: list[tuple[str, str]] = []

    def fetch(repo, filename):
        fetched.append((repo, filename))
        return f"/cache/{filename}"

    backend = CohereTranscribeBackend(runtime=runtime, fetch=fetch, **kwargs)
    backend.fetched = fetched  # type: ignore[attr-defined]
    return backend, runtime


def speech(seconds: float = 1.0) -> np.ndarray:
    t = np.arange(int(seconds * 16_000)) / 16_000
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


# -- loading -------------------------------------------------------------------------


def test_the_precision_picks_the_file() -> None:
    backend, runtime = make(precision="int8")
    backend.load()
    assert runtime.loads[0][0] == "/cache/cohere-transcribe-2.0-nano-Q8_0.gguf"

    backend, runtime = make(model="cohere-transcribe-2.0", precision="float16")
    backend.load()
    assert backend.fetched == [  # type: ignore[attr-defined]
        ("handy-computer/cohere-transcribe-2.0-gguf", "cohere-transcribe-2.0-F16.gguf")
    ]


def test_an_unknown_model_names_the_ones_there_are() -> None:
    backend, _ = make(model="small")
    with pytest.raises(AsrLoadError, match="cohere-transcribe-2.0-nano"):
        backend.load()


def test_float32_is_refused_rather_than_guessed() -> None:
    backend, _ = make(precision="float32")
    with pytest.raises(AsrLoadError, match="int8 or float16"):
        backend.load()


def test_a_language_outside_the_fourteen_is_refused_and_whisper_named() -> None:
    backend, runtime = make(language="sv")
    with pytest.raises(AsrLoadError, match="Whisper"):
        backend.load()
    assert runtime.loads == []


def test_no_language_means_detect() -> None:
    backend, runtime = make(language=None)
    backend.load()
    backend.transcribe(speech())
    assert runtime.runs[-1][1]["language"] is None


@pytest.mark.parametrize(
    ("device", "available", "expected"),
    [
        ("cpu", ("vulkan",), "cpu"),
        ("auto", ("vulkan",), "auto"),
        ("cuda", ("vulkan",), "vulkan"),
        ("cuda", ("rocm",), "rocm"),
    ],
)
def test_the_device_becomes_a_runtime_backend(device, available, expected) -> None:
    backend, runtime = make(FakeRuntime(available=available), device=device)
    backend.load()
    assert runtime.loads[0][1] == expected


def test_asking_for_a_gpu_where_there_is_none_says_so() -> None:
    backend, _ = make(FakeRuntime(available=()), device="cuda")
    with pytest.raises(AsrLoadError, match="Vulkan"):
        backend.load()


def test_runs_on_reports_the_device_the_model_landed_on() -> None:
    backend, _ = make(FakeRuntime(kind="vulkan"))
    backend.load()
    assert backend.capabilities.runs_on == "cuda"

    backend, _ = make(device="cpu")
    backend.load()
    assert backend.capabilities.runs_on == "cpu"


def test_load_warms_the_model_on_noise_not_zeros() -> None:
    backend, runtime = make()
    backend.load()
    assert len(runtime.runs) == 1
    assert np.max(np.abs(runtime.runs[0][0])) > 0


def test_a_failed_download_names_the_file_and_its_size() -> None:
    def fetch(repo, filename):
        raise OSError("network unreachable")

    backend = CohereTranscribeBackend(runtime=FakeRuntime(), fetch=fetch)
    with pytest.raises(AsrLoadError, match=r"528 MB.*network unreachable"):
        backend.load()


def test_unload_closes_the_session_before_the_model() -> None:
    backend, runtime = make()
    backend.load()
    backend.unload()
    assert runtime.closed == ["session", "model"]
    assert not backend.is_loaded


# -- transcribing --------------------------------------------------------------------


def test_words_come_back_in_seconds_relative_to_the_array() -> None:
    backend, _ = make()
    backend.load()
    result = backend.transcribe(speech())

    assert [(w.text, w.start, w.end) for w in result.words] == [
        ("Hello", 0.0, 0.4),
        ("there.", 0.45, 0.9),
    ]


def test_it_has_no_opinion_rather_than_a_made_up_one() -> None:
    backend, _ = make()
    backend.load()
    result = backend.transcribe(speech())

    assert result.no_speech_prob is None
    assert result.avg_logprob is None
    assert all(w.confidence is None for w in result.words)


def test_the_prompt_is_never_sent() -> None:
    backend, runtime = make()
    backend.load()
    backend.transcribe(speech(), prompt="Kubernetes, gRPC")

    assert backend.capabilities.accepts_prompt is False
    assert "prompt" not in runtime.runs[-1][1]
    assert "vocabulary" not in runtime.runs[-1][1]


def test_digital_silence_is_answered_without_the_model() -> None:
    """Measured: exact zeros make the model loop "I'm gonna go ahead and do this." to its budget."""
    backend, runtime = make()
    backend.load()
    before = len(runtime.runs)

    result = backend.transcribe(np.zeros(16_000 * 5, dtype=np.float32))

    assert result.is_empty()
    assert len(runtime.runs) == before


def test_a_run_of_zeros_inside_speech_is_dithered_but_speech_is_not_changed() -> None:
    backend, runtime = make()
    backend.load()
    audio = np.concatenate([speech(1.0), np.zeros(16_000 * 3, dtype=np.float32)])

    backend.transcribe(audio)
    sent = runtime.runs[-1][0]

    assert np.all(sent[16_000:] != 0.0)
    assert float(np.max(np.abs(sent - audio))) < DITHER * 8


def test_a_buffer_too_short_for_the_model_is_empty() -> None:
    backend, _ = make()
    backend.load()
    assert backend.transcribe(speech(0.01)).is_empty()


def test_a_truncated_decode_keeps_its_partial_text() -> None:
    backend, runtime = make()
    backend.load()
    runtime.answer = OutputTruncated(words(("partial", 0, 300)))

    assert backend.transcribe(speech()).text == "partial"


def test_the_transcript_style_reaches_the_runtime() -> None:
    backend, runtime = make(transcript_style="clean")
    backend.load()
    backend.transcribe(speech())
    assert runtime.runs[-1][1]["transcript_style"] == "clean"


def test_transcribing_before_load_is_an_error() -> None:
    backend, _ = make()
    with pytest.raises(AsrLoadError):
        backend.transcribe(speech())


# -- registration --------------------------------------------------------------------


def test_it_is_listed_with_its_models_and_languages() -> None:
    info = next(b for b in available_backends() if b.backend_id == "cohere-transcribe")

    assert [m["name"] for m in info.models] == [
        "cohere-transcribe-2.0-nano",
        "cohere-transcribe-2.0",
    ]
    assert info.capabilities.languages == LANGUAGES
    assert info.capabilities.accepts_prompt is False


def test_configuration_reaches_the_backend() -> None:
    config = AsrConfig(
        backend="cohere-transcribe",
        model="cohere-transcribe-2.0",
        device="cpu",
        precision="float16",
        language="de",
        transcript_style="clean",
    )
    backend = build_in_process(config)

    assert isinstance(backend, CohereTranscribeBackend)
    assert backend.model_id == "cohere-transcribe:cohere-transcribe-2.0:float16"


def test_it_runs_in_its_own_process_like_whisper() -> None:
    from app.services.asr.isolated import IsolatedAsrBackend

    backend = build_backend(
        AsrConfig(backend="cohere-transcribe", model="cohere-transcribe-2.0-nano")
    )
    assert isinstance(backend, IsolatedAsrBackend)


def test_every_device_offered_offers_both_precisions() -> None:
    support = compute_support()
    for device in support["devices"]:
        assert support[device] == ["int8", "float16"]


# -- the pipeline around it ----------------------------------------------------------


def test_the_phrase_list_still_runs_when_the_model_gives_no_verdict() -> None:
    """With no ``no_speech_prob`` the first tier abstains, and the phrase list is what is left."""
    from app.config.schema import HallucinationConfig
    from app.services.asr.contract import AsrResult, WordToken
    from app.services.asr.hallucination import judge

    invented = AsrResult(words=[WordToken("Thank", 0.0, 0.3), WordToken("you.", 0.3, 0.6)])
    spoken = AsrResult(words=[WordToken("Kelp", 0.0, 0.4), WordToken("grows.", 0.4, 0.9)])
    config = HallucinationConfig()

    assert judge(invented, 1.5, config) is not None
    assert judge(spoken, 1.5, config) is None


def test_a_first_load_says_it_is_downloading_and_how_much(monkeypatch) -> None:
    import huggingface_hub
    from app.services.asr.registry import load_note

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, name: None)
    config = AsrConfig(backend="cohere-transcribe", model="cohere-transcribe-2.0")
    assert load_note(config) == "Downloading cohere-transcribe-2.0 (2.35 GB, first use only)"

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, name: "/x.gguf")
    assert load_note(config) == "Loading model"


def test_other_engines_still_just_say_loading() -> None:
    from app.services.asr.registry import load_note

    assert load_note(AsrConfig(backend="faster-whisper", model="small")) == "Loading model"


def test_cached_weights_load_without_asking_the_network(monkeypatch) -> None:
    import huggingface_hub

    calls: list[dict] = []

    def hf_hub_download(repo, filename, **kwargs):
        calls.append(kwargs)
        return f"/cache/{filename}"

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", hf_hub_download)
    backend = CohereTranscribeBackend(runtime=FakeRuntime())
    backend.load()

    assert calls == [{"local_files_only": True}]


def test_uncached_weights_are_downloaded(monkeypatch) -> None:
    import huggingface_hub

    calls: list[dict] = []

    def hf_hub_download(repo, filename, **kwargs):
        calls.append(kwargs)
        if kwargs.get("local_files_only"):
            raise FileNotFoundError(filename)
        return f"/cache/{filename}"

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", hf_hub_download)
    CohereTranscribeBackend(runtime=FakeRuntime()).load()

    assert calls == [{"local_files_only": True}, {}]
