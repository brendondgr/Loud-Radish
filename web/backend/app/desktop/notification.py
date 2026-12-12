"""A desktop notification, so a dictation says what it is doing where the user is looking.

Named `notification` rather than `notify` for the same reason `keystroke.py` is not `paste.py`: the
package exports the function, and a module and a function of the same name shadow each other in a
way that surfaces as `'function' object has no attribute 'notify'`.

A dictation is the feature where **nobody is looking at the browser**. The words are meant to appear
in the window the user is typing in, so a banner on a tab behind three other windows is a message
nobody receives.

## How it is sent (D-089)

The same way as the owner's other project, GAIFA, whose notifications work on this desktop:

- **`notify-send` first**, run as a subprocess with every field set explicitly: `--app-name`,
  `--urgency`, `--expire-time`, `--print-id` (so the notice can be closed later), `--icon` as an
  absolute path to the logo, and the `resident` hint on a notice that stays until it is closed.
  The body is escaped, because Plasma reads it as markup and a bare `&` or `<` breaks it.
- **`org.freedesktop.Notifications` over `jeepney`** only when `notify-send` is not installed, with
  the same fields. `close` always goes this way, because `notify-send` cannot close anything.

**The icon is a PNG** (`brand/radish-256.png`, rendered from the SVG), not the SVG itself, which is
75 KB at 1254 px with C2PA metadata in it. Every daemon draws a 256-px PNG.

**The timeout is explicit:** ten seconds, as GAIFA uses, or 0 for a notice that stays. The first
version sent -1 ("the desktop decides") and replaced one notification id for its whole life; KDE
ignores a replacement for a notification it has already expired, so only the first one was ever
seen.

Never raises: a notification that cannot be sent must not be what breaks the feature it reports on.
"""

from __future__ import annotations

import html
import logging
import shutil
import subprocess

from .. import branding, paths
from .outcome import Outcome

logger = logging.getLogger(__name__)

BUS = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
IFACE = "org.freedesktop.Notifications"

URGENCY_LOW, URGENCY_NORMAL, URGENCY_CRITICAL = 0, 1, 2
_URGENCY_NAMES = {URGENCY_LOW: "low", URGENCY_NORMAL: "normal", URGENCY_CRITICAL: "critical"}

#: How long an ordinary notification stays up, in milliseconds.
DEFAULT_TIMEOUT_MS = 10_000

#: A notification that stays until it is closed. What a recording in progress needs: one that
#: expired after a few seconds would say nothing for the rest of a two-minute dictation.
PERSISTENT = 0

#: The logo, as a file every notification daemon can draw.
LOGO_FILE = paths.STATIC_DIR / branding.NOTIFICATION_ICON_PATH

#: How long `notify-send` may take to hand back the notification's id.
SEND_TIMEOUT_S = 5.0


def notify(
    summary: str,
    body: str = "",
    *,
    urgency: int = URGENCY_NORMAL,
    replaces: int = 0,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> Outcome:
    """Show one notification. Returns its id in ``detail`` so it can be closed or replaced.

    Replace only a notification that is still on screen: KDE updates an expired one in its history
    and shows nothing.
    """
    tool = shutil.which("notify-send")
    if tool:
        sent = _send_with_tool(tool, summary, body, urgency, replaces, timeout_ms)
        if sent.ok:
            return sent
        logger.debug("notify-send did not work (%s); trying the bus directly", sent.detail)
    return _send_over_bus(summary, body, urgency, replaces, timeout_ms)


def command(
    tool: str,
    summary: str,
    body: str = "",
    *,
    urgency: int = URGENCY_NORMAL,
    replaces: int = 0,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> list[str]:
    """The `notify-send` command line for one notification. Its own function so it can be tested."""
    cmd = [
        tool,
        f"--app-name={branding.APP_NAME}",
        f"--urgency={_URGENCY_NAMES.get(urgency, 'normal')}",
        f"--expire-time={max(0, timeout_ms)}",
        "--print-id",
    ]
    if timeout_ms == PERSISTENT:
        cmd.append("--hint=boolean:resident:true")
    icon = icon_path()
    if icon:
        cmd.append(f"--icon={icon}")
    if replaces:
        cmd.append(f"--replace-id={replaces}")
    cmd += ["--", summary, escape(body)]
    return cmd


def close(notification_id: int) -> Outcome:
    """Take a notification off the screen. A missing or already-closed id is not an error."""
    if notification_id <= 0:
        return Outcome(False, detail="no notification to close")
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        with open_dbus_connection(bus="SESSION") as connection:
            address = DBusAddress(object_path=PATH, bus_name=BUS, interface=IFACE)
            connection.send_and_get_reply(
                new_method_call(address, "CloseNotification", "u", (notification_id,))
            )
    except Exception as exc:  # noqa: BLE001 - no daemon, no bus
        logger.debug("Could not close notification %s: %s", notification_id, exc)
        return Outcome(False, detail=str(exc))
    return Outcome(True, "freedesktop", str(notification_id))


def escape(text: str) -> str:
    """Plain text made safe for a server that reads the body as markup, as Plasma does."""
    return html.escape(text, quote=False)


def icon_path() -> str:
    """The logo's absolute path, or nothing when the file is missing from this checkout."""
    return str(LOGO_FILE) if LOGO_FILE.is_file() else ""


def available() -> bool:
    """Whether a notification daemon is on the bus."""
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        with open_dbus_connection(bus="SESSION") as connection:
            address = DBusAddress(object_path=PATH, bus_name=BUS, interface=IFACE)
            connection.send_and_get_reply(new_method_call(address, "GetServerInformation"))
    except Exception:  # noqa: BLE001
        return False
    return True


# -- the two ways of sending ---------------------------------------------------------------------


def _send_with_tool(
    tool: str, summary: str, body: str, urgency: int, replaces: int, timeout_ms: int
) -> Outcome:
    cmd = command(tool, summary, body, urgency=urgency, replaces=replaces, timeout_ms=timeout_ms)
    try:
        done = subprocess.run(  # noqa: S603 - a fixed tool, arguments as a list
            cmd,
            capture_output=True,
            text=True,
            timeout=SEND_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Outcome(False, "notify-send", str(exc))
    first = done.stdout.strip().splitlines()[0] if done.stdout.strip() else ""
    if done.returncode != 0 or not first.isdigit():
        return Outcome(False, "notify-send", (done.stderr or done.stdout).strip()[:300])
    return Outcome(True, "notify-send", first)


def _send_over_bus(
    summary: str, body: str, urgency: int, replaces: int, timeout_ms: int
) -> Outcome:
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection
    except ImportError:
        return Outcome(False, detail="neither notify-send nor the D-Bus client is installed")

    hints: dict[str, tuple[str, object]] = {"urgency": ("y", urgency)}
    if timeout_ms == PERSISTENT:
        hints["resident"] = ("b", True)
    try:
        with open_dbus_connection(bus="SESSION") as connection:
            address = DBusAddress(object_path=PATH, bus_name=BUS, interface=IFACE)
            reply = connection.send_and_get_reply(
                new_method_call(
                    address,
                    "Notify",
                    "susssasa{sv}i",
                    (
                        branding.APP_NAME,
                        replaces,
                        icon_path() or branding.APP_SLUG,
                        summary,
                        escape(body),
                        [],
                        hints,
                        timeout_ms,
                    ),
                )
            )
    except Exception as exc:  # noqa: BLE001 - no daemon, no bus, or a desktop without either
        logger.debug("Could not notify: %s", exc)
        return Outcome(False, detail=str(exc))
    return Outcome(True, "freedesktop", str(reply.body[0]))
