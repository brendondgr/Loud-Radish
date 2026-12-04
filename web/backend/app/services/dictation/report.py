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
    """The lines under the headline. Each one appears only when there is something to say."""
    lines: list[str] = []
    if state.state == "error" and state.error:
        lines.append(state.error)

    timings = state.timings
    recorded = timings.get("recorded", state.seconds)
    if recorded:
        lines.append(f"Recorded {duration(recorded)}")

    if "transcribe" in timings:
        pieces = f" in {state.chunks} chunks" if state.chunks > 1 else ""
        lines.append(f"Transcribed{pieces} in {duration(timings['transcribe'])}")

    tokens = state.tokens
    if tokens.get("requests"):
        line = f"Tidied in {duration(timings.get('tidy_work', 0.0))}"
        total = tokens.get("prompt", 0) + tokens.get("completion", 0)
        if total:
            about = "about " if tokens.get("estimated") else ""
            line += f" · {about}{tokens['prompt']:,} tokens in, {tokens['completion']:,} out"
        lines.append(line)

    lines.extend(state.notes)

    if "total" in timings and state.text:
        lines.append(f"Ready {duration(timings['total'])} after you stopped")
    return "\n".join(lines)


def duration(seconds: float) -> str:
    """``0.9 s``, ``42 s``, ``2 min 05 s``: precise where a tenth matters, not where it does not."""
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest:02d} s"


__all__ = ["body", "duration", "headline"]
