"""What a dictation shows on the desktop: the logo while recording, then a summary (D-089).

The first version replaced one notification as the dictation went along. KDE ignores a
replacement for a notification it has already expired, so once the first "Listening…" timed out,
every later notice, in that dictation and every one after it, went to the history unseen. These
tests pin the shape that replaced it: a persistent recording notice that is closed when the key is
pressed again, and a *new* notification afterwards that says what happened.
"""

from __future__ import annotations

import asyncio

import pytest
from app.config import ConfigStore
from app.desktop import notification
from app.services.dictation import DictationService, report
from app.services.llm.contract import LlmChunk, LlmUsage

from tests.transcription.test_dictation import (  # noqa: F401 - `desk` is a fixture
    FakeAsr,
    FakeLlm,
    FakeSource,
    Loudness,
    _settle,
    desk,
    tone,
)


class Screen:
    """A notification daemon that hands out ids and remembers what is still showing."""

    def __init__(self) -> None:
        self.shown: list[dict] = []
        self.closed: list[int] = []
        self._next = 40

    def notify(self, summary: str, body: str = "", **options):  # noqa: ANN201
        self._next += 1
        self.shown.append({"id": self._next, "summary": summary, "body": body, **options})
        return notification.Outcome(True, "fake", str(self._next))

    def close(self, identifier: int) -> None:
        self.closed.append(identifier)

    def last(self) -> dict:
        return self.shown[-1]


@pytest.fixture
def screen() -> Screen:
    return Screen()


@pytest.fixture
def build(tmp_path, desk, screen):  # noqa: F811 - `desk` is the imported fixture
    def make(*, llm=None, asr=None, source=None, **settings):
        store = ConfigStore(config_path=tmp_path / "config.json")
        store.update(
            {
                "dictation.directory": str(tmp_path / "dictations"),
                # No endpoint to probe in a test: the fake model is taken at its word.
                "dictation.cleanup_probe_s": 0.5,
                **settings,
            },
            layer="user",
        )
        return DictationService(
            config_provider=store.resolve,
            asr_provider=lambda: asr or FakeAsr(),
            backend_factory=lambda: llm or FakeLlm(),
            source_factory=lambda _config: source or FakeSource(audio=tone(2.0)),
            detector_factory=lambda _config: Loudness(),
            notifier=screen.notify,
            closer=screen.close,
        )

    return make


def _dictate(service) -> None:
    service.start()
    service.finish()
    _settle(service)


def test_the_recording_notice_stays_until_the_key_is_pressed_again(build, screen) -> None:
    service = build(**{"dictation.cleanup": "off"})

    service.start()
    recording = screen.last()
    assert recording["summary"] == "Recording"
    assert recording["timeout_ms"] == notification.PERSISTENT
    assert screen.closed == []

    service.finish()
    assert screen.closed == [recording["id"]]
    _settle(service)


def test_every_dictation_gets_its_own_notices_and_none_replaces_another(build, screen) -> None:
    service = build(**{"dictation.cleanup": "off"})

    _dictate(service)
    _dictate(service)

    summaries = [entry["summary"] for entry in screen.shown]
    assert summaries == ["Recording", "Pasted 10 words", "Recording", "Pasted 10 words"]
    assert all(not entry.get("replaces") for entry in screen.shown)
    assert screen.closed == [screen.shown[0]["id"], screen.shown[2]["id"]]


def test_the_summary_says_how_long_each_part_took(build, screen) -> None:
    service = build(**{"dictation.cleanup": "off"})
    _dictate(service)

    body = screen.last()["body"]
    assert body.splitlines() == [
        "Recorded: 2.0 s",
        f"Transcription: {report.duration(service.state().timings['transcribe'])}",
        "LLM Tidying: N/A",
        f"Total: {report.duration(service.state().timings['total'])}",
    ]


class CountingLlm(FakeLlm):
    """A model whose provider reports its own token counts."""

    async def complete_with_usage(self, messages, options=None):  # noqa: ANN001, ANN201
        return await self.complete(messages, options), LlmUsage(120, 30)


def test_the_tidy_reports_the_providers_own_token_counts(build, screen) -> None:
    service = build(llm=CountingLlm())
    _dictate(service)

    body = screen.last()["body"]
    assert "LLM Tidying: 150 tokens, " in body
    assert "~" not in body
    assert service.state().tokens == {
        "requests": 1,
        "prompt": 120,
        "completion": 30,
        "estimated": False,
    }
    assert "tidy_work" in service.state().timings


def test_counts_the_provider_did_not_send_are_estimated_and_say_so(build, screen) -> None:
    service = build()
    _dictate(service)

    state = service.state()
    assert state.tokens["estimated"] is True
    assert state.tokens["prompt"] > state.tokens["completion"] > 0
    assert "LLM Tidying: ~" in screen.last()["body"]


def test_a_paste_that_did_not_happen_is_in_the_summary(build, screen, desk) -> None:  # noqa: F811
    desk.paste_ok = False
    _dictate(build(**{"dictation.cleanup": "off"}))

    assert screen.last()["summary"] == "Copied 10 words"
    assert "Not pasted: press paste yourself" in screen.last()["body"]


def test_a_cancelled_dictation_takes_the_recording_notice_down(build, screen) -> None:
    service = build()
    service.start()
    recording = screen.last()

    service.cancel()

    assert screen.closed == [recording["id"]]
    assert screen.last()["summary"] == "Dictation cancelled"


def test_reaching_the_limit_is_in_the_summary(build, screen) -> None:
    service = build(
        source=FakeSource(audio=tone(7.0)),
        **{"dictation.max_seconds": 6.0, "dictation.cleanup": "off"},
    )
    service.start()
    _settle(service, timeout=10.0)

    assert "stopped at the 0.1-minute limit" in screen.last()["summary"]
    assert screen.closed, "the recording notice must come down when the limit stops it"


def test_a_tidy_with_no_model_says_only_n_a(build, screen) -> None:
    class Missing(FakeLlm):
        async def complete(self, messages, _options=None):  # noqa: ANN001
            raise RuntimeError("No local server address is set.")

    _dictate(build(llm=Missing()))

    body = screen.last()["body"]
    assert "LLM Tidying: N/A" in body
    assert "server address" not in body


@pytest.mark.parametrize(
    ("seconds", "said"),
    [(0.94, "0.9 s"), (42.4, "42 s"), (125.0, "2 min 05 s")],
)
def test_durations_read_naturally(seconds: float, said: str) -> None:
    assert report.duration(seconds) == said


def test_every_notification_carries_the_logo_as_a_png() -> None:
    assert notification.LOGO_FILE.is_file()
    assert notification.LOGO_FILE.suffix == ".png"
    cmd = notification.command("notify-send", "Recording", "Press the key again.")
    assert f"--icon={notification.LOGO_FILE}" in cmd
    assert "--app-name=Loud Radish" in cmd
    assert "--print-id" in cmd
    assert "--expire-time=10000" in cmd


def test_the_recording_notice_is_resident_and_does_not_expire() -> None:
    cmd = notification.command("notify-send", "Recording", timeout_ms=notification.PERSISTENT)
    assert "--expire-time=0" in cmd
    assert "--hint=boolean:resident:true" in cmd
    assert not any(part.startswith("--replace-id") for part in cmd)


def test_the_body_is_escaped_for_a_server_that_reads_markup() -> None:
    cmd = notification.command("notify-send", "Pasted", "Tom & Jerry <3")
    assert cmd[-3:] == ["--", "Pasted", "Tom &amp; Jerry &lt;3"]


def test_the_id_notify_send_prints_is_what_comes_back(monkeypatch) -> None:
    import subprocess

    seen: list[list[str]] = []

    def run(cmd, **_kwargs):  # noqa: ANN001, ANN202
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="117\n", stderr="")

    monkeypatch.setattr(notification.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(notification.subprocess, "run", run)

    sent = notification.notify("Recording", timeout_ms=notification.PERSISTENT)
    assert sent.ok and sent.detail == "117" and sent.backend == "notify-send"
    assert seen[0][0] == "/usr/bin/notify-send"


def test_closing_nothing_does_not_touch_the_bus() -> None:
    assert not notification.close(0)


def test_complete_with_usage_keeps_what_the_stream_reported() -> None:
    from app.services.llm.contract import LlmBackend

    class Streaming(LlmBackend):
        provider_id = model_id = endpoint = "fake"
        capabilities = None

        async def list_models(self):  # noqa: ANN202
            return []

        async def stream(self, messages, options=None):  # noqa: ANN001, ANN202
            yield LlmChunk(text="Hello ")
            yield LlmChunk(text="there.")
            yield LlmChunk(done=True, usage=LlmUsage(7, 2))

    text, usage = asyncio.run(Streaming().complete_with_usage([]))
    assert text == "Hello there."
    assert usage == LlmUsage(7, 2)
    assert asyncio.run(Streaming().complete([])) == "Hello there."
