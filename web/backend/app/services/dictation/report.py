"""What a finished dictation says about itself, in the notification that follows it (D-089).

While the key is held, one notification with the logo says *recording* and stays up. When the key
is pressed again it is closed, and once the words have arrived a new one reports what happened: how
many words, how long the recording was, how long the speech model and the language model took,
and how many tokens the tidy cost.

**Plain text, one fact per line.** Notification daemons differ in how much markup they accept, and
a line that reads correctly as plain text reads correctly everywhere.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import DictationState


def headline(state: DictationState) -> str:
    """The notification's summary line: what happened, in a few words."""
    if state.state == "error":
        return "Dictation failed"
    if not state.text:
        return "Nothing was said"
    words = len(state.text.split())
    verb = "Pasted" if state.delivered else "Copied"
    line = f"{verb} {words} word{'' if words == 1 else 's'}"
    if state.capped_at:
        line += f" · stopped at the {state.capped_at:g}-minute limit"
    return line


def body(state: DictationState) -> str:
    """The lines under the headline: one short ``Label: value`` each, no explanations.

    The owner asked for it kept this simple. Why a tidy did not run goes to the log, not here.
    """
    lines: list[str] = []
    if state.state == "error" and state.error:
        lines.append(state.error)

    timings = state.timings
    recorded = timings.get("recorded", state.seconds)
    if recorded:
        lines.append(f"Recorded: {duration(recorded)}")

    if "transcribe" in timings:
        pieces = f" ({state.chunks} chunks)" if state.chunks > 1 else ""
        lines.append(f"Transcription: {duration(timings['transcribe'])}{pieces}")

    if state.text or state.tokens:
        lines.append(f"LLM Tidying: {tidying(state)}")

    lines.extend(state.notes)

    if "total" in timings and state.text:
        lines.append(f"Total: {duration(timings['total'])}")
    return "\n".join(lines)


def tidying(state: DictationState) -> str:
    """``412 tokens, 1.9 s``, ``~412 tokens, 1.9 s`` when estimated, or ``N/A`` when the model
    answered nothing (cleanup off, no model, or every request failed)."""
    tokens = state.tokens
    total = int(tokens.get("prompt", 0)) + int(tokens.get("completion", 0))
    if not total:
        return "N/A"
    about = "~" if tokens.get("estimated") else ""
    return f"{about}{total:,} tokens, {duration(state.timings.get('tidy_work', 0.0))}"


def duration(seconds: float) -> str:
    """``0.9 s``, ``42 s``, ``2 min 05 s``: precise where a tenth matters, not where it does not."""
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest:02d} s"


__all__ = ["body", "duration", "headline", "tidying"]
