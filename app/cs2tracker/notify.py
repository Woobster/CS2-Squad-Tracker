"""Windows notifications, through the PowerShell that comes with Windows (nothing to install).

Player names end up in the text, so it is XML-escaped and handed over base64-encoded: it is
never part of the script. PowerShell runs on its own thread; problems are only logged.
"""
import base64
import logging
import os
import subprocess
import threading
from typing import Callable
from xml.sax.saxutils import escape, quoteattr

log = logging.getLogger("cs2tracker.clips.notify")    # goes to clips.log

APP_ID = "CS2SquadTracker"
APP_NAME = "CS2 Squad Tracker"
TIMEOUT_S = 30

# Windows shows the sender's name from this per-user registry key.
_HEAD = f"""$ErrorActionPreference = 'Stop'
$key = 'HKCU:\\Software\\Classes\\AppUserModelId\\{APP_ID}'
if (-not (Test-Path $key)) {{ New-Item -Path $key -Force | Out-Null }}
New-ItemProperty -Path $key -Name DisplayName -Value '{APP_NAME}' -Force | Out-Null
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime] | Out-Null
"""


def toast_xml(text: str, url: str) -> str:
    return (f'<toast activationType="protocol" launch={quoteattr(url)}><visual>'
            f'<binding template="ToastGeneric"><text>{APP_NAME}</text><text>{escape(text)}</text>'
            "</binding></visual></toast>")


def show_script(text: str, url: str, tag: str) -> str:
    xml = base64.b64encode(toast_xml(text, url).encode("utf-8")).decode()
    safe_tag = "".join(c for c in str(tag) if c.isalnum())[:16] or "clip"
    return _HEAD + f"""$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{xml}')))
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
$toast.Tag = '{safe_tag}'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($toast)
"""


def clear_script() -> str:
    return _HEAD + (f"[Windows.UI.Notifications.ToastNotificationManager]::History.Clear('{APP_ID}')\n")


def _run(script: str, run=subprocess.run) -> bool:
    """Run a script and wait for it. Returns whether it worked; never raises."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        proc = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                   capture_output=True, text=True, errors="replace", timeout=TIMEOUT_S,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        log.exception("couldn't run PowerShell for a notification")
        return False
    if proc.returncode != 0:
        log.error("notification failed: %s", (proc.stderr or "").strip()[-1000:])
        return False
    return True


def _background(script: str) -> None:
    if os.name == "nt":
        threading.Thread(target=_run, args=(script,), daemon=True).start()


def notifier(base_url: Callable[[], str | None]) -> Callable[[str, int], None]:
    """notify(text, match_id): show it; a click opens that match in the browser."""
    def notify(text: str, match_id: int) -> None:
        url = base_url()
        if url:
            _background(show_script(text, f"{url}#matches/{match_id}", str(match_id)))
    return notify


def clear_old() -> None:
    """The app's address changes with every start: drop notifications that lead nowhere."""
    _background(clear_script())


def show_test(base_url: str | None) -> bool:
    """The Settings page's test button: waits, so it can say whether Windows took it."""
    if os.name != "nt":
        return False
    return _run(show_script("Notifications work. Clip-worthy plays will show up like this.",
                            f"{base_url or ''}#matches", "test"))
