"""Whether the tidy has a model to ask, found out before anyone waits on it (D-088).

Measured on 2026-11-16: for seven weeks, every dictation's tidy request had failed. The configured
endpoint was a relay whose model list did not include the configured model and whose only upstream
was marked unhealthy. Most of the time it answered with a 404 or a 503 within a second. Every
so often it held the request for 19 to 21 seconds first, and that wait was the whole delay the
user saw.
Transcription took half a second throughout, and both the GPU and the CPU sat idle while the request
waited.

So before the tidy is attempted, the endpoint is asked for its model list (``GET /models``) under a
hard deadline. The deadline counts from the start of the request, not just from the connection,
because an SSH tunnel accepts a connection at once even when nothing answers on the far end. An
endpoint that does not answer, cannot be reached, or does not list the configured model means this
dictation is pasted exactly as transcribed, **as if cleanup were off**. Nothing is persisted, so the
next dictation asks again and the tidy comes back as soon as the model does.

**The question is asked when the key is first pressed, not when it is pressed again.** The probe
runs while the user is still talking, so its answer is ready by the time the transcript is. The only
dictation that ever waits for it is one shorter than the deadline, made while the endpoint hangs.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

from ...config.schema import AppConfig

logger = logging.getLogger(__name__)


def check(config: AppConfig, backend_factory: Callable[[], Any]) -> tuple[bool, str]:
    """Ask the endpoint whether it has the configured model. Returns ``(available, why_not)``.

    Bounded by ``dictation.cleanup_probe_s`` from start to finish. A backend that cannot list its
    models is taken at its word, since a missing list does not show that the model is absent. The
    same goes for an endpoint that lists none: `LlmBackend.test` draws the same line.
    """
    deadline = config.dictation.cleanup_probe_s
    try:
        backend = backend_factory()
    except Exception as exc:  # noqa: BLE001 - no backend at all is an answer too
        return False, f"no language model is configured ({exc})"

    lister = getattr(backend, "list_models", None)
    if lister is None:
        return True, ""
    endpoint = getattr(backend, "endpoint", "") or "the language model"

    async def bounded() -> list[Any]:
        return await asyncio.wait_for(lister(), timeout=deadline)

    try:
        models = asyncio.run(bounded())
    except TimeoutError:
        return False, f"{endpoint} did not answer within {deadline:g} s"
    except Exception as exc:  # noqa: BLE001 - unreachable, refused, unreadable
        return False, f"{endpoint} could not be reached ({exc})"

    wanted = getattr(backend, "model_id", "") or ""
    names = [str(getattr(model, "id", "")) for model in models or []]
    if wanted and names and wanted not in names:
        return False, f"{endpoint} has no model called {wanted!r}"
    return True, ""


class TidyProbe:
    """One `check`, started now on its own thread and read later.

    The answer is read with a deadline slightly past the probe's own, so a check that somehow
    ignores its bound still cannot hold the dictation.
    """

    def __init__(self, config: AppConfig, backend_factory: Callable[[], Any]) -> None:
        self._deadline = config.dictation.cleanup_probe_s
        self._answer: tuple[bool, str] = (False, "the check did not finish")
        self._thread = threading.Thread(
            target=self._run, args=(config, backend_factory), name="dictation-probe", daemon=True
        )
        self._thread.start()

    def _run(self, config: AppConfig, backend_factory: Callable[[], Any]) -> None:
        try:
            self._answer = check(config, backend_factory)
        except Exception as exc:  # noqa: BLE001 - a background thread has nowhere to raise
            self._answer = (False, f"the check failed ({exc})")

    def result(self) -> tuple[bool, str]:
        """Wait, briefly at most, for the answer."""
        self._thread.join(timeout=self._deadline + 0.25)
        if self._thread.is_alive():
            return False, f"the language model did not answer within {self._deadline:g} s"
        return self._answer


__all__ = ["TidyProbe", "check"]
