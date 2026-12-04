"""Press a key, speak, press it again, and the words arrive where you were typing (D-049).

**Not a fourth capture mode.** `live`, `recorded` and `window` are the modes (D-020), mirrored in
`modes.js` and guarded by a test that keeps the two in step; a dictation is not a fourth kind of
capture but a short recording with somewhere to deliver the result. It also stays out of
`SessionManager`, which is at 782 lines against a 800-line cap and would gain a whole second
lifecycle for something that needs none of its machinery — no transcript store, no polish worker,
no WebSocket fan-out, no session folder.

What it does share is **the warm speech model**. `AsrLifecycle` is expensive to load and the
session manager already owns one; a dictation that loaded its own would spend several seconds
before it heard anything, which is the one thing this feature cannot afford.

## The shape of it, and why

The pipeline is `record → transcribe → tidy → clipboard → paste`, and two decisions in it were
forced by measurement rather than taste.

**The text is pasted exactly once.** Tidying the transcript through the language model was measured
at 8-10 seconds warm on this machine. It is tempting to paste the raw text immediately and replace
it when the tidied version arrives — and that is wrong: the second paste lands wherever the caret
has moved to in the meantime, so the user ends up with both versions, in two places, one of them
mid-word. So the tidy is bounded by `cleanup_timeout_s` and falls back to the raw transcript, and
whichever text wins is pasted once.

**The delivery runs in the background and the caller returns immediately.** The keystroke that
stops a dictation must not hold an HTTP request open for twenty seconds; the tray and the desktop's
own notifications report progress instead.

**Two notifications per dictation, never one replaced (D-089).** One with the logo says *recording*
and stays until the key is pressed again, then is closed. When the words have arrived a new one
reports what happened: words, timings, and the tidy's tokens (`report.py`). The first version
replaced a single notification as the dictation progressed, and KDE ignores a replacement for a
notification it has already expired, so after the first few seconds of the first dictation nothing
more was ever shown.

**The tidy of one chunk runs while the next is transcribed (D-063).** The speech model and the
language model are different resources, so running them in sequence made a long dictation wait
for both in full; the state says `tidying` only once the last chunk has been decoded, because
until then the user is waiting on the speech model whatever the tidy is doing beside it.

**The recording is cut where the speaker paused, never on a clock (D-061).** The first version
went through the batch pass's thirty-second windows and came back with "..." where a window had
cut a phrase in half. Now `pipeline.py` finds the silences, ends every chunk inside one, hands each
chunk to the model whole, and tidies each on its own — so a dictation can run for half an hour and
lose nothing at a boundary, and reaching the length limit delivers what was said rather than
dropping it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...config.schema import AppConfig
from ...desktop import clipboard, keystroke
from ...desktop.notification import PERSISTENT, close, notify
from ..audio.formats import SAMPLE_RATE
from ..recording.sink import WavSink
from ..vad import build_detector
from ..vad.base import VoiceActivityDetector
from . import pipeline, report
from .probe import TidyProbe

logger = logging.getLogger(__name__)

#: The states a dictation passes through. Strings rather than an enum so they cross the HTTP
#: boundary and reach the tray unchanged.
IDLE = "idle"
RECORDING = "recording"
TRANSCRIBING = "transcribing"
TIDYING = "tidying"
DELIVERING = "delivering"
DONE = "done"
ERROR = "error"

#: Below this much **captured audio**, whatever arrived is a cough or a key pressed twice.
#: Transcribing it wastes a second, and pasting the model's guess at silence into a document is
#: worse than doing nothing.
#:
#: Measured against the recording's own duration rather than the wall clock between the two
#: keypresses. They are nearly the same in real use and completely different when the microphone is
#: a stub, but more to the point the wall clock is not the question being asked: how long the key
#: was held says nothing about whether any sound was captured while it was.
MIN_SECONDS = 0.4

#: How long to wait for a cold speech model before giving up on this dictation. Loading `base` on
#: this machine takes a few seconds; a minute means something is wrong that waiting will not fix.
MODEL_LOAD_TIMEOUT_S = 60.0


class DictationError(RuntimeError):
    """Something a user needs told, in words they can act on."""


@dataclass
class DictationState:
    """What the dictation is doing, for the API, the tray, and the tests."""

    state: str = IDLE
    seconds: float = 0.0
    text: str = ""
    raw_text: str = ""
    tidied: bool = False
    delivered: bool = False
    error: str = ""
    backend: str = ""
    started_at: str = ""
    timings: dict[str, float] = field(default_factory=dict)
    #: How many pieces the recording was cut into, each ending in a pause (D-061).
    chunks: int = 0
    #: What the tidy cost: ``requests``, ``prompt`` and ``completion`` tokens, and whether the
    #: counts are ``estimated``. Empty when there was no tidy (D-089).
    tokens: dict[str, Any] = field(default_factory=dict)
    #: Things the summary notification should mention: a paste that did not happen, a tidy that
    #: was skipped.
    notes: list[str] = field(default_factory=list)
    #: The length limit in minutes, when the recording was stopped by it rather than by the key.
    capped_at: float = 0.0

    @property
    def recording(self) -> bool:
        return self.state == RECORDING

    @property
    def busy(self) -> bool:
        """Whether a dictation is anywhere in its pipeline."""
        return self.state in (RECORDING, TRANSCRIBING, TIDYING, DELIVERING)

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "recording": self.recording,
            "busy": self.busy,
            "seconds": round(self.seconds, 2),
            "text": self.text,
            "tidied": self.tidied,
            "delivered": self.delivered,
            "error": self.error,
            "backend": self.backend,
            "started_at": self.started_at,
            "timings": {name: round(value, 2) for name, value in self.timings.items()},
            "chunks": self.chunks,
            "tokens": dict(self.tokens),
            "notes": list(self.notes),
            "capped_at": self.capped_at,
        }

    def summary(self) -> str:
        """One line for the control script and the notification."""
        if self.state == ERROR:
            return self.error or "dictation failed"
        if self.state == DONE and self.text:
            words = len(self.text.split())
            where = "pasted" if self.delivered else "copied"
            return f"{where} {words} word{'s' if words != 1 else ''}"
        if self.state == DONE:
            return "nothing was said"
        return self.state


class DictationService:
    """Owns at most one dictation at a time.

    One at a time, deliberately: two dictations would race for the microphone, for the speech model
    and for the clipboard, and the loser would paste the wrong words into whatever is focused.
    """

    def __init__(
        self,
        *,
        config_provider: Callable[[], AppConfig],
        asr_provider: Callable[[], Any],
        backend_factory: Callable[[], Any],
        source_factory: Callable[[AppConfig], Any] | None = None,
        detector_factory: Callable[[AppConfig], VoiceActivityDetector] | None = None,
        session_busy: Callable[[], bool] = lambda: False,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
        notifier: Callable[..., Any] = notify,
        closer: Callable[[int], Any] = close,
    ) -> None:
        self._config_provider = config_provider
        self._asr_provider = asr_provider
        self._backend_factory = backend_factory
        self._source_factory = source_factory or _default_source
        # The detector that finds the pauses a recording is cut at. The configured one by
        # default, so the same Silero model that gates the live path marks the silences here.
        self._detector_factory = detector_factory or (lambda config: build_detector(config.vad))
        self._session_busy = session_busy
        self._emit = emit or (lambda _name, _payload: None)
        self._notify = notifier
        self._close = closer

        self._lock = threading.RLock()
        self._state = DictationState()
        self._source: Any = None
        self._sink: WavSink | None = None
        self._path: Path | None = None
        self._started: float = 0.0
        #: When the key was pressed the second time, for "ready N s after you stopped".
        self._stopped: float = 0.0
        #: The *recording* notification while it is on screen, else 0.
        self._notification_id = 0
        self._worker: threading.Thread | None = None
        self._warming: threading.Thread | None = None
        #: Whether the running recording has hit `max_seconds`. Reset on every start.
        self._capped = False
        #: Whether the tidy has a model to ask, asked while the user talks (D-088).
        self._probe: TidyProbe | None = None

    # -- what it is doing ------------------------------------------------------------

    def state(self) -> DictationState:
        with self._lock:
            fields = vars(self._state)
            snapshot = DictationState(
                **{
                    **fields,
                    "timings": dict(fields["timings"]),
                    "tokens": dict(fields["tokens"]),
                    "notes": list(fields["notes"]),
                }
            )
            if snapshot.state == RECORDING:
                snapshot.seconds = time.monotonic() - self._started
            return snapshot

    # -- the two halves of a keypress ------------------------------------------------

    def toggle(self) -> DictationState:
        """Start a dictation, or finish the one running. What one key does."""
        with self._lock:
            running = self._state.state == RECORDING
        return self.finish() if running else self.start()

    def start(self) -> DictationState:
        config = self._config_provider()
        if not config.dictation.enabled:
            raise DictationError("Dictation is switched off in Settings.")

        with self._lock:
            if self._state.busy:
                raise DictationError(f"A dictation is already {self._state.state}.")
        if self._session_busy():
            raise DictationError(
                "A recording is running. Dictation shares the microphone, so stop it first."
            )

        asr = self._asr_provider()
        if asr is None:
            raise DictationError("There is no speech model on this server.")

        started_at = datetime.now(UTC)
        path = _dictation_path(config, started_at)
        path.parent.mkdir(parents=True, exist_ok=True)
        sink = WavSink(path, max_minutes=config.dictation.max_seconds / 60.0)
        source = self._source_factory(config)

        # **Recording before the microphone opens, not after.** The first frame can arrive inside
        # `source.start` itself, and the cap it may trip needs the recording to already exist.
        with self._lock:
            self._source, self._sink, self._path = source, sink, path
            self._started = time.monotonic()
            self._stopped = 0.0
            self._capped = False
            self._state = DictationState(
                state=RECORDING, started_at=started_at.isoformat(timespec="seconds")
            )

        def on_frame(frame: Any) -> None:
            # The sink answers whether the cap was reached. Nothing said after it is captured,
            # so the dictation ends there and delivers what was — rather than staying "recording"
            # over a file that stopped growing.
            if sink.write(frame):
                self._cap_reached(sink)

        try:
            source.start(on_frame, self._on_source_error)
        except Exception as exc:
            with self._lock:
                self._source = self._sink = self._path = None
                self._state = DictationState(state=IDLE)
            sink.close()
            path.unlink(missing_ok=True)
            raise DictationError(f"The microphone could not be opened: {exc}") from exc

        # **The model is loaded while the user is already talking, not before they may start.**
        # Refusing a dictation because nothing has opened the browser yet defeats the whole point
        # of a key that works without one, and the load takes about as long as a sentence — so it
        # happens during the recording, in the background, and is waited for at the end.
        if not getattr(asr, "is_ready", False):
            self._warm(asr)

        # **The same goes for the tidy's model (D-088).** Whether it is there is asked now, so the
        # answer is ready when the transcript is, and an endpoint that has no such model costs
        # nothing at all rather than a request that hangs for twenty seconds.
        self._probe = (
            TidyProbe(config, self._backend_factory) if config.dictation.cleanup == "llm" else None
        )

        self._show_recording()
        self._publish()
        return self.state()

    def _warm(self, asr: Any) -> None:
        """Start loading the speech model on a background thread. Idempotent and quiet."""
        with self._lock:
            if self._warming is not None and self._warming.is_alive():
                return

            wanted = self._config_provider().asr

            def load() -> None:
                try:
                    # **The resolved config, not the one the lifecycle was built with.** The
                    # session manager is constructed by `create_app` and the config file is read in
                    # the lifespan that runs afterwards, so a bare `load()` uses the built-in
                    # default — which is the mock backend. Caught by a dictation that transcribed
                    # a silent room into a confident sentence in 0.0 seconds.
                    asyncio.run(asr.load(wanted))
                except Exception as exc:  # noqa: BLE001 - reported when the words are needed
                    logger.info("Could not load the speech model for dictation: %s", exc)

            self._warming = threading.Thread(target=load, name="dictation-warm", daemon=True)
            self._warming.start()

    def finish(self) -> DictationState:
        """Stop recording and hand the rest to a worker thread. Returns straight away."""
        with self._lock:
            if self._state.state != RECORDING:
                raise DictationError("Nothing is being dictated.")
            source, sink, path = self._source, self._sink, self._path
            self._stopped = time.monotonic()
            elapsed = self._stopped - self._started
            self._source = self._sink = None
            self._state.state = TRANSCRIBING
            self._state.seconds = elapsed

        _quietly(source.stop)
        _quietly(sink.close)
        self._hide_recording()

        captured = sink.samples / float(sink.sample_rate or SAMPLE_RATE)
        with self._lock:
            self._state.seconds = captured
        self._publish()

        if captured < MIN_SECONDS:
            self._settle(DONE, text="", delivered=False, seconds=captured)
            _discard(path)
            return self.state()

        self._worker = threading.Thread(
            target=self._deliver, args=(path, captured), name="dictation", daemon=True
        )
        self._worker.start()
        return self.state()

    def cancel(self) -> DictationState:
        """Throw the recording away. Nothing is transcribed and nothing is pasted."""
        with self._lock:
            source, sink, path = self._source, self._sink, self._path
            self._source = self._sink = None
            self._state = DictationState(state=IDLE)
        _quietly(source.stop if source else None)
        _quietly(sink.close if sink else None)
        _discard(path)
        self._hide_recording()
        self._announce("Dictation cancelled", "Nothing was transcribed or pasted.")
        self._publish()
        return self.state()

    def _cap_reached(self, sink: WavSink) -> None:
        """The recording hit `max_seconds`. Finish it, once, off the microphone's thread.

        Off that thread because `finish` stops the source, and a capture stream cannot be stopped
        from inside its own callback. Once, because the sink reports the cap on every frame after
        it. And only for the sink that is *still* this dictation's — a late frame from a source
        that has been told to stop must not end the next dictation.
        """
        with self._lock:
            if self._sink is not sink or self._capped:
                return
            self._capped = True
            self._state.capped_at = self._config_provider().dictation.max_seconds / 60.0

        def stop() -> None:
            try:
                self.finish()
            except DictationError as exc:
                logger.debug("The cap arrived after the dictation had ended: %s", exc)

        threading.Thread(target=stop, name="dictation-cap", daemon=True).start()

    # -- the pipeline ----------------------------------------------------------------

    def _deliver(self, path: Path, captured: float) -> None:
        """Transcribe, tidy, copy, paste. Runs on its own thread; never raises out of it."""
        config = self._config_provider()
        timings: dict[str, float] = {"recorded": captured}
        chunks = 0
        try:
            outcome, chunks = self._transcribe(path, config)
            timings["transcribe"] = outcome.transcribe_s
            if config.dictation.cleanup == "llm":
                # The wait *after* transcription, which is the only part of the tidy anyone
                # experiences: every earlier chunk was tidied while a later one transcribed.
                timings["tidy"] = outcome.tidy_wait_s
                # And the whole of it, overlapped or not, for the summary notification.
                timings["tidy_work"] = outcome.tally.seconds
            tokens = _tokens_of(outcome.tally)
            if outcome.tally.requests and outcome.raw and not outcome.all_tidied:
                self._note("Some of it was not tidied, so it was pasted as spoken.")

            if not outcome.raw:
                self._settle(
                    DONE,
                    text="",
                    delivered=False,
                    seconds=captured,
                    timings=timings,
                    chunks=chunks,
                    tokens=tokens,
                )
                _discard(path, keep=config.dictation.keep_audio)
                return

            self._set_state(DELIVERING)
            delivered, backend = self._hand_over(outcome.text, config)

            # **The tidying up happens before `done`, not after it.** Settling first published a
            # state that said the dictation had finished while the recording was still on disk and
            # the sidecar not yet written — so anything acting on "done" raced the cleanup. Caught
            # by a test that looked for the discarded audio and found it about two runs in five.
            _write_sidecar(path, outcome.text, outcome.raw)
            _discard(path, keep=config.dictation.keep_audio)
            _prune(Path(config.dictation.directory), config.dictation.keep_transcripts)

            self._settle(
                DONE,
                text=outcome.text,
                raw_text=outcome.raw,
                seconds=captured,
                tidied=outcome.all_tidied,
                delivered=delivered,
                backend=backend,
                timings=timings,
                chunks=chunks,
                tokens=tokens,
            )
        except Exception as exc:  # noqa: BLE001 - a background thread has nowhere to raise
            logger.exception("Dictation failed")
            self._settle(ERROR, error=str(exc), timings=timings, chunks=chunks)
            _discard(path, keep=True)

    def _transcribe(self, path: Path, config: AppConfig) -> tuple[pipeline.Delivered, int]:
        """The clip through the warm model, a pause-bounded chunk at a time (D-061), each chunk
        tidied while the next transcribes (D-063).

        Returns what was produced, and how many chunks there were.
        """
        asr = self._asr_provider()
        warming = self._warming
        if warming is not None and warming.is_alive():
            warming.join(timeout=MODEL_LOAD_TIMEOUT_S)
        if not getattr(asr, "is_ready", False):
            raise DictationError(
                "The speech model would not load, so what you said could not be transcribed. "
                "The recording has been kept."
            )
        chunks = pipeline.cut_at_pauses(path, config, self._detector_factory(config))
        tidy = config.dictation.cleanup == "llm" and self._tidy_available(config)

        def transcription_done() -> None:
            # Only now does the state say *tidying*: until the last chunk is decoded the user is
            # waiting on the speech model, whatever the tidy worker is doing beside it.
            if tidy:
                self._set_state(TIDYING)

        # No notification per chunk any more (D-089): the tray shows the state, and the
        # notification after the recording is the summary.
        outcome = pipeline.transcribe_and_tidy(
            chunks,
            asr.transcribe,
            config,
            self._backend_factory,
            tidy=tidy,
            on_transcription_done=transcription_done,
        )
        return outcome, len(chunks)

    def _tidy_available(self, config: AppConfig) -> bool:
        """The probe's answer, or a fresh one when the dictation began without it (D-088)."""
        probe = self._probe or TidyProbe(config, self._backend_factory)
        available, why_not = probe.result()
        if not available:
            logger.info("Skipping the tidy because %s; pasting what was said", why_not)
            self._note(f"Not tidied: {why_not}.")
        return available

    def _hand_over(self, text: str, config: AppConfig) -> tuple[bool, str]:
        """Clipboard first, then the keystroke — and only if the clipboard really took it."""
        copied = clipboard.copy(text)
        if not copied.ok:
            raise DictationError(f"The clipboard would not take the text: {copied.describe()}")

        if not config.dictation.paste:
            return False, copied.backend

        # **Verified before pressing paste.** Pasting over a clipboard that still holds the
        # previous thing puts someone else's text into the document and looks like it worked.
        landed = clipboard.read_back()
        if landed and landed.strip() != text.strip():
            self._note("Not pasted: the clipboard did not take the new text.")
            return False, copied.backend

        pressed = keystroke.paste(config.dictation.paste_chord)
        if not pressed.ok:
            self._note(f"Could not paste it for you ({pressed.describe()}). Press paste yourself.")
            return False, copied.backend

        return True, pressed.backend

    # -- housekeeping ----------------------------------------------------------------

    def _on_source_error(self, error: Exception) -> None:
        logger.warning("The dictation microphone reported %s", error)

    def _set_state(self, state: str) -> None:
        with self._lock:
            self._state.state = state
        self._publish()

    def _note(self, line: str) -> None:
        with self._lock:
            self._state.notes.append(line)

    def _settle(self, state: str, **fields: Any) -> None:
        with self._lock:
            current = vars(self._state)
            current.update(state=state, **fields)
            if self._stopped:
                current["timings"] = {
                    **current["timings"],
                    "total": time.monotonic() - self._stopped,
                }
            self._state = DictationState(**current)
        self._publish()
        # The summary, as a notification of its own: the recording one is already closed.
        final = self.state()
        self._announce(report.headline(final), report.body(final))

    def _publish(self) -> None:
        self._emit("dictation.state", self.state().as_dict())

    def _show_recording(self) -> None:
        """The logo and *recording*, on screen until the key is pressed again."""
        self._hide_recording()
        identifier = self._announce(
            "Recording", "Press the key again when you have finished.", timeout_ms=PERSISTENT
        )
        with self._lock:
            self._notification_id = identifier

    def _hide_recording(self) -> None:
        with self._lock:
            identifier, self._notification_id = self._notification_id, 0
        if identifier:
            _quietly(lambda: self._close(identifier))

    def _announce(self, summary: str, body: str, **options: Any) -> int:
        """A new notification, never a replacement (D-089). Returns its id, or 0."""
        try:
            result = self._notify(summary, body, **options)
        except Exception:  # noqa: BLE001
            return 0
        if getattr(result, "ok", False) and str(result.detail).isdigit():
            return int(result.detail)
        return 0


# -- module helpers ------------------------------------------------------------------


def _tokens_of(tally: pipeline.TidyTally) -> dict[str, Any]:
    if not tally.requests:
        return {}
    return {
        "requests": tally.requests,
        "prompt": tally.prompt_tokens,
        "completion": tally.completion_tokens,
        "estimated": tally.estimated,
    }


def _default_source(config: AppConfig):  # noqa: ANN202
    from ..audio.sources.device import DeviceSource

    return DeviceSource(device_id=config.audio.device_id, frame_ms=config.audio.frame_ms)


def _dictation_path(config: AppConfig, when: datetime) -> Path:
    stamp = when.strftime("%Y%m%d-%H%M%S")
    return Path(config.dictation.directory).expanduser() / f"{stamp}.wav"


def _quietly(action: Callable[[], Any] | None) -> None:
    if action is None:
        return
    try:
        action()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignoring %s while tearing a dictation down", exc)


def _discard(path: Path | None, *, keep: bool = False) -> None:
    if path is None or keep:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("Could not remove %s: %s", path, exc)


def _write_sidecar(path: Path, text: str, raw: str) -> None:
    """The words, next to where the audio was. Recoverable when a paste lands somewhere wrong."""
    import json

    try:
        path.with_suffix(".json").write_text(
            json.dumps(
                {"text": text, "raw": raw, "at": datetime.now(UTC).isoformat(timespec="seconds")},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logger.debug("Could not write the dictation sidecar: %s", exc)


def _prune(directory: Path, keep: int) -> None:
    """Keep the newest ``keep`` transcripts and nothing else.

    Dictation is the one part of this application that produces a file every time a key is pressed.
    679 empty session databases were deleted one plan ago; this is what stops that happening again
    from the other end.
    """
    try:
        sidecars = sorted(directory.glob("*.json"), key=lambda item: item.name, reverse=True)
    except OSError:
        return
    for stale in sidecars[keep:]:
        _discard(stale)
        _discard(stale.with_suffix(".wav"))


__all__ = ["DictationError", "DictationService", "DictationState"]
