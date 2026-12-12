"""Cohere Transcribe 2 and Transcribe 2 Nano, through transcribe.cpp (D-090).

The second engine behind Seam A, beside faster-whisper. Both models are Conformer encoders with a
small Transformer decoder, released by Cohere on 2026-12-07 under Apache 2.0. They run here as GGUF
files on **transcribe.cpp**, a ggml runtime whose Python wheel ships a CPU build and a Vulkan build
in one file. That is why this needs no PyTorch and no ROCm wheel: the Radeon is reached through
Vulkan, the API llama.cpp already uses on this machine.

What it does that Whisper does not, measured on this machine (`docs/deployment.md`): Nano ran the
five reference talks at about 150x real time on the GPU at a 2.9% word error rate, and both models
returned nothing for low-level noise where Whisper is known to invent "thank you".

What it does not do, and how the pipeline is told:

* **No prompt.** The model has no prompt input, so ``accepts_prompt`` is false and the engine
  stops building biasing prompts. A biasing field that silently does nothing would be D-055 again.
* **No confidence.** transcribe.cpp returns no token probabilities for this family, so
  ``no_speech_prob``, ``avg_logprob`` and per-word confidence are all ``None`` — "no opinion",
  never a made-up number. The phrase list in ``hallucination.py`` still runs.
* **Fourteen languages.** Anything else is refused at load, naming Whisper as the engine for it.
* **No detected language.** Auto mode transcribes in whatever was spoken but does not say which,
  so the result's language is the configured one, or ``None``.

**Digital silence makes it loop.** An array of exact zeros comes back as "I'm gonna go ahead and do
this." repeated until the decode budget runs out, measured on 2026-12-12; noise as quiet as 1e-6
does not. Real microphones never deliver exact zeros, but this application does: the warm-up pass,
a muted mixer input, and the gap held where a capture stalled (D-036). So an all-zero buffer is
answered without the model, and every other buffer gets dither at about -100 dBFS, far below
anything a microphone records, so a run of zeros inside speech is never exactly zero either.
"""

from __future__ import annotations

import ctypes.util
import glob
import logging
import time
from typing import Any, Final

import numpy as np

from .contract import (
    AsrBackend,
    AsrCapabilities,
    AsrLoadError,
    AsrResult,
    AsrUnavailableError,
    WordToken,
)

logger = logging.getLogger(__name__)

BACKEND_ID: Final = "cohere-transcribe"

#: The two models, smallest first. Each maps a precision to the GGUF that provides it, in the
#: repositories transcribe.cpp publishes and checks against the reference implementation.
MODELS: Final[dict[str, dict[str, Any]]] = {
    "cohere-transcribe-2.0-nano": {
        "repo": "handy-computer/cohere-transcribe-2.0-nano-gguf",
        "files": {
            "int8": "cohere-transcribe-2.0-nano-Q8_0.gguf",
            "float16": "cohere-transcribe-2.0-nano-F16.gguf",
        },
        "size": {"int8": "528 MB", "float16": "942 MB"},
    },
    "cohere-transcribe-2.0": {
        "repo": "handy-computer/cohere-transcribe-2.0-gguf",
        "files": {
            "int8": "cohere-transcribe-2.0-Q8_0.gguf",
            "float16": "cohere-transcribe-2.0-F16.gguf",
        },
        "size": {"int8": "2.35 GB", "float16": "4.2 GB"},
    },
}
DEFAULT_MODEL: Final = "cohere-transcribe-2.0-nano"

#: Every language the model was trained on. The model refuses any other code.
LANGUAGES: Final = [
    "en",
    "fr",
    "de",
    "it",
    "es",
    "pt",
    "el",
    "nl",
    "pl",
    "zh",
    "ja",
    "ko",
    "vi",
    "ar",
]

#: The model's own chunker cuts at quiet points every 35 s or less, so longer arrays are fine. This
#: is the bound the streaming buffer is held under, as with Whisper's 30 s.
MAX_AUDIO_SECONDS: Final = 35.0

#: transcribe.cpp rejects anything shorter than two frame hops.
MIN_SAMPLES: Final = 320

#: At or below this peak the buffer is digital silence: answered as empty, without the model.
SILENT_PEAK: Final = 1e-7

#: Standard deviation of the dither added to every other buffer: about -100 dBFS.
DITHER: Final = 1e-5

PRECISIONS: Final = ("int8", "float16")
TRANSCRIPT_STYLES: Final = ("verbatim", "clean")


class CohereTranscribeBackend(AsrBackend):
    """Drives a Cohere Transcribe 2 model on transcribe.cpp behind the ASR interface."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        device: str = "auto",
        precision: str = "int8",
        language: str | None = "en",
        transcript_style: str = "verbatim",
        runtime: Any | None = None,
        fetch: Any | None = None,
    ) -> None:
        self._model_name = model
        self._device = device
        self._precision = precision
        self._language = language or None
        self._style = transcript_style
        #: The ``transcribe_cpp`` module, injectable so tests need neither the library nor weights.
        self._runtime = runtime
        #: ``(repo, filename) -> path``; ``huggingface_hub.hf_hub_download`` unless injected.
        self._fetch = fetch
        self._model: Any | None = None
        self._session: Any | None = None
        self._device_kind: str | None = None

    # -- identity ------------------------------------------------------------------

    @property
    def backend_id(self) -> str:
        """Stable identifier used in configuration."""
        return BACKEND_ID

    @property
    def model_id(self) -> str:
        """Identifier recorded on segments this backend produces."""
        return f"{BACKEND_ID}:{self._model_name}:{self._precision}"

    @property
    def capabilities(self) -> AsrCapabilities:
        """What this backend can do. ``runs_on`` is the device actually used once loaded."""
        if self._device_kind is not None:
            on_gpu = self._device_kind != "cpu"
        else:
            on_gpu = self._device == "cuda" or (self._device == "auto" and gpu_present())
        return AsrCapabilities(
            word_timestamps=True,
            streaming_native=False,
            accepts_prompt=False,
            languages=list(LANGUAGES),
            max_audio_seconds=MAX_AUDIO_SECONDS,
            runs_on="cuda" if on_gpu else "cpu",
            confidence=False,
        )

    @property
    def is_loaded(self) -> bool:
        """Whether the model is loaded and ready."""
        return self._session is not None

    # -- lifecycle -----------------------------------------------------------------

    def load(self) -> None:
        """Fetch the weights if needed, load them, and run one warm pass."""
        if self._session is not None:
            return
        repo, filename = self._weights()
        if self._language is not None and self._language not in LANGUAGES:
            raise AsrLoadError(
                f"Cohere Transcribe does not support the language {self._language!r}. It covers "
                f"{', '.join(LANGUAGES)}. Choose one of those, leave the language blank to detect "
                "it, or use the Whisper engine, which covers the rest."
            )
        if self._style not in TRANSCRIPT_STYLES:
            raise AsrLoadError(f"Unknown transcript style {self._style!r}; use verbatim or clean.")

        runtime = self._runtime or _import_runtime()
        started = time.monotonic()
        path = self._download(repo, filename)
        try:
            model = runtime.Model(path, backend=self._runtime_backend(runtime))
            session = model.session()
        except Exception as exc:  # noqa: BLE001 - the cause matters more than the type
            raise AsrLoadError(self._load_failure_message(exc)) from exc

        self._model, self._session = model, session
        self._device_kind = _device_kind(model)
        # Warmed here rather than in `warm_up`: through the isolated worker the default warm-up
        # sends zeros, which this backend answers without running the model at all.
        self._run(_quiet_noise(1.0))
        logger.info(
            "Loaded %s on %s in %.1f s",
            self.model_id,
            self._device_kind,
            time.monotonic() - started,
        )

    def unload(self) -> None:
        """Release the model and its device memory."""
        session, model = self._session, self._model
        self._session = self._model = None
        self._device_kind = None
        for handle in (session, model):
            if handle is not None:
                try:
                    handle.close()
                except Exception:  # noqa: BLE001 - releasing must never fail a teardown
                    logger.debug("Closing %r failed", handle, exc_info=True)

    def warm_up(self) -> None:
        """Nothing to do: :meth:`load` already ran a warm pass on the device."""

    # -- transcription -------------------------------------------------------------

    def transcribe(self, audio: np.ndarray, prompt: str | None = None) -> AsrResult:
        """Transcribe one buffer, returning word tokens with **relative** timestamps.

        ``prompt`` is ignored: the model has no prompt input (``accepts_prompt`` is false).
        """
        if self._session is None:
            raise AsrLoadError("Transcribe called before the model was loaded")

        array = np.ascontiguousarray(audio, dtype=np.float32).ravel()
        if array.size < MIN_SAMPLES or float(np.max(np.abs(array))) <= SILENT_PEAK:
            return AsrResult(words=[], language=self._language, model_id=self.model_id)

        started = time.monotonic()
        result = self._run(_dither(array))
        words = [
            WordToken(text=text, start=word.t0_ms / 1000.0, end=word.t1_ms / 1000.0)
            for word in result.words
            if (text := str(word.text).strip())
        ]
        return AsrResult(
            words=words,
            language=self._language,
            inference_seconds=time.monotonic() - started,
            model_id=self.model_id,
        )

    # -- internals -----------------------------------------------------------------

    def _run(self, array: np.ndarray) -> Any:
        """One pass, keeping the partial text when the decode hits its budget."""
        runtime = self._runtime or _import_runtime()
        try:
            return self._session.run(
                array,
                language=self._language,
                timestamps="word",
                transcript_style=self._style,
            )
        except runtime.OutputTruncated as exc:
            # A decode that loops runs to the 512-token budget. The partial text is kept and the
            # streaming engine's repetition guard deals with the rest.
            logger.warning(
                "%s stopped a pass at its decode budget (%s); keeping the partial text",
                self.model_id,
                type(exc).__name__,
            )
            if exc.partial_result is None:
                raise
            return exc.partial_result

    def _weights(self) -> tuple[str, str]:
        entry = MODELS.get(self._model_name)
        if entry is None:
            raise AsrLoadError(
                f"Cohere Transcribe has no model {self._model_name!r}. "
                f"Choose one of: {', '.join(MODELS)}."
            )
        filename = entry["files"].get(self._precision)
        if filename is None:
            raise AsrLoadError(f"Cohere Transcribe runs at int8 or float16, not {self._precision}.")
        return entry["repo"], filename

    def _download(self, repo: str, filename: str) -> str:
        fetch = self._fetch
        if fetch is None:
            try:
                from huggingface_hub import hf_hub_download
            except ImportError as exc:
                raise AsrUnavailableError(
                    "huggingface_hub is not installed. Reinstall the dependencies with: uv sync"
                ) from exc
            # The cache first, without the network: a plain call asks huggingface.co about the
            # file on every load even when it is already on disk, which is a request per model
            # load the user did not ask for and a load that waits on the network.
            try:
                return str(hf_hub_download(repo, filename, local_files_only=True))
            except Exception:  # noqa: BLE001 - not cached yet; fetched below
                pass
            fetch = hf_hub_download
        size = MODELS[self._model_name]["size"].get(self._precision, "")
        logger.info("Downloading %s from %s (%s, first use only)", filename, repo, size)
        try:
            return str(fetch(repo, filename))
        except Exception as exc:  # noqa: BLE001 - network and cache errors vary widely
            raise AsrLoadError(
                f"Could not download {filename} ({size}) from {repo}: {exc}. Check the network, "
                "or the space in the Hugging Face cache."
            ) from exc

    def _runtime_backend(self, runtime: Any) -> str:
        """Turn the configured device into one transcribe.cpp understands."""
        if self._device == "cpu":
            return "cpu"
        if self._device == "auto":
            return "auto"
        for name in ("vulkan", "rocm", "cuda"):
            try:
                if runtime.backend_available(name):
                    return name
            except Exception:  # noqa: BLE001 - an unknown name in an older runtime
                continue
        raise AsrLoadError(
            "No GPU is available to Cohere Transcribe (it uses Vulkan). Check that the Vulkan "
            "driver is installed (`vulkaninfo --summary`), or set Run on to CPU."
        )

    def _load_failure_message(self, exc: Exception) -> str:
        detail = str(exc).lower()
        if "memory" in detail:
            return (
                f"Not enough memory to load {self._model_name} at {self._precision}. Try "
                "cohere-transcribe-2.0-nano, int8, or Run on: CPU."
            )
        return f"Could not load {self._model_name} ({type(exc).__name__}: {exc})."


def _import_runtime() -> Any:
    try:
        import transcribe_cpp
    except ImportError as exc:
        raise AsrUnavailableError(
            "transcribe-cpp is not installed. Reinstall the dependencies with: uv sync"
        ) from exc
    return transcribe_cpp


def _device_kind(model: Any) -> str:
    """``cpu``, ``vulkan``, ``rocm`` … for the device the model actually landed on."""
    try:
        return str(model.device.kind) or "cpu"
    except Exception:  # noqa: BLE001 - a runtime that cannot say is assumed to be on the CPU
        return "cpu"


def _dither(array: np.ndarray) -> np.ndarray:
    """Add noise at about -100 dBFS, the same noise every time, so no stretch is exactly zero."""
    rng = np.random.default_rng(0)
    return (array + rng.normal(0.0, DITHER, array.size).astype(np.float32)).astype(np.float32)


def _quiet_noise(seconds: float) -> np.ndarray:
    """Room-tone-quiet noise for the warm pass: the model runs on it and returns nothing."""
    rng = np.random.default_rng(1)
    return rng.normal(0.0, 1e-3, int(seconds * 16_000)).astype(np.float32)


def is_available() -> bool:
    """Whether the runtime is installed, without importing it (which would start Vulkan)."""
    import importlib.util

    return importlib.util.find_spec("transcribe_cpp") is not None


def gpu_present() -> bool:
    """Whether a Vulkan GPU looks usable, without loading Vulkan into the server process.

    Importing transcribe.cpp enumerates the GPUs through the driver. The server keeps GPU drivers
    out of its own process (D-071), so this checks for the loader and a render node instead.
    """
    return bool(ctypes.util.find_library("vulkan")) and bool(glob.glob("/dev/dri/renderD*"))


def compute_support() -> dict[str, list[str]]:
    """Devices and precisions to offer. ``cuda`` is the contract's word for "a GPU"."""
    devices = ["auto", "cpu"] + (["cuda"] if gpu_present() else [])
    return {"devices": devices, **{device: list(PRECISIONS) for device in devices}}


def model_list() -> list[dict[str, str]]:
    """The models offered in the settings, with sizes and what they are good for."""
    return [
        {
            "name": "cohere-transcribe-2.0-nano",
            "size": "528 MB",
            "note": "Recommended. The fastest engine here: about 25x real time live on the GPU.",
        },
        {
            "name": "cohere-transcribe-2.0",
            "size": "2.35 GB",
            "note": "Most accurate engine here, and still about 12x real time live on the GPU.",
        },
    ]


def load_note(model: str, precision: str) -> str:
    """Say "Downloading …" when the weights are not cached yet, else "Loading model".

    Asks the cache only, never the network: this runs in the server while the load starts.
    """
    entry = MODELS.get(model)
    filename = entry["files"].get(precision) if entry else None
    if filename is None:
        return "Loading model"
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return "Loading model"
    cached = try_to_load_from_cache(entry["repo"], filename)
    if isinstance(cached, str):
        return "Loading model"
    return f"Downloading {model} ({entry['size'][precision]}, first use only)"
