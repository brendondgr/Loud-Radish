"""Cohere Transcribe 2 Nano for real, on the GPU (D-090). Opt-in: ``--run-real-asr``.

The first run downloads the 528 MB Q8_0 weights into the Hugging Face cache. The speech is one of
the tracked talk scripts in ``docs/assets/talks/`` read by ``espeak-ng``, as D-087 voiced them.
"""

from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
import soxr
from app.services.asr.cohere import CohereTranscribeBackend

pytestmark = pytest.mark.real_asr

TALK = Path(__file__).resolve().parents[2] / "docs" / "assets" / "talks" / "2-reefs.txt"


@pytest.fixture(scope="module")
def nano():
    # The GPU, through Vulkan: the device this engine is used on. A machine without one skips.
    from app.services.asr.cohere import gpu_present

    if not gpu_present():
        pytest.skip("no Vulkan GPU on this machine")
    backend = CohereTranscribeBackend(device="cuda")
    backend.load()
    yield backend
    backend.unload()


@pytest.fixture(scope="module")
def reefs(tmp_path_factory) -> np.ndarray:
    if shutil.which("espeak-ng") is None:
        pytest.skip("espeak-ng is not installed")
    path = tmp_path_factory.mktemp("talk") / "reefs.wav"
    subprocess.run(
        ["espeak-ng", "-v", "en-gb", "-s", "165", "-f", str(TALK), "-w", str(path)], check=True
    )
    with wave.open(str(path)) as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    return soxr.resample(pcm / 32767, rate, 16_000).astype(np.float32)


def test_it_hears_the_talk_with_ordered_relative_times(nano, reefs) -> None:
    result = nano.transcribe(reefs)

    assert "kelp" in result.text.lower()
    assert "urchin" in result.text.lower()
    starts = [w.start for w in result.words]
    assert starts == sorted(starts)
    assert 0.0 <= starts[0] < 2.0
    assert result.words[-1].end <= reefs.size / 16_000 + 0.5


def test_silence_and_quiet_noise_come_back_empty(nano) -> None:
    assert nano.transcribe(np.zeros(16_000 * 10, dtype=np.float32)).is_empty()
    noise = np.random.default_rng(3).normal(0, 1e-3, 16_000 * 10).astype(np.float32)
    assert nano.transcribe(noise).is_empty()
