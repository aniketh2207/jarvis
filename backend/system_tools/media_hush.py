"""Keep other apps quiet while Jarvis is listening, thinking or speaking.

Every app that is making sound is muted, which works for any player. Players that support
Windows media controls are also paused, so nothing is missed. Back on standby, only what was
muted or paused here is put back.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from backend.system_tools.volume import _com_scope

logger = logging.getLogger(__name__)

SCAN_SECONDS = 0.3  # How often to look for new sounds while Jarvis is busy
SLOW_RETRY_SECONDS = 5.0  # For a muted app that has since been closed
QUICK_RETRY_WINDOW_SECONDS = 3.0
PLAYER_TIMEOUT_SECONDS = 2.0
PLAYER_START_TIMEOUT_SECONDS = 15.0
_AUDIO_SESSION_ACTIVE = 1
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# A fixed script that only understands the words pause, resume and forget. It remembers which
# players it paused and answers each word with how many that is.
_PLAYER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($operation, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    if ($task.Wait(1000)) { $task.Result }
}
$managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$manager = Await ($managerType::RequestAsync()) $managerType
$paused = @{}
while ($null -ne ($word = [Console]::In.ReadLine())) {
    try {
        foreach ($session in $manager.GetSessions()) {
            $app = $session.SourceAppUserModelId
            $info = $session.GetPlaybackInfo()
            $status = $info.PlaybackStatus.ToString()
            if ($word -eq 'pause' -and $status -eq 'Playing' -and $info.Controls.IsPauseEnabled) {
                if (Await ($session.TryPauseAsync()) ([bool])) { $paused[$app] = $true }
            }
            if ($word -eq 'resume' -and $status -eq 'Paused' -and $paused[$app]) {
                [void](Await ($session.TryPlayAsync()) ([bool]))
            }
        }
    } catch { }
    if ($word -ne 'pause') { $paused.Clear() }
    [Console]::Out.WriteLine($paused.Count)
}
"""


class AppSound(Protocol):
    """One app's sound in the Windows volume mixer."""

    app: str
    active: bool
    muted: bool

    def set_muted(self, muted: bool) -> None: ...


class _MixerSound:
    def __init__(self, session: Any) -> None:
        self._volume = session.SimpleAudioVolume
        self.app = str(session.Identifier)
        self.active = session.State == _AUDIO_SESSION_ACTIVE
        self.muted = bool(self._volume.GetMute())

    def set_muted(self, muted: bool) -> None:
        self._volume.SetMute(int(muted), None)


def list_app_sounds() -> list[AppSound]:
    """List other apps in the volume mixer; Jarvis and Windows' own sounds are left out."""
    from pycaw.pycaw import AudioUtilities

    ignored = (0, os.getpid())
    sounds: list[AppSound] = []
    for session in AudioUtilities.GetAllSessions():
        try:
            if session.ProcessId not in ignored:
                sounds.append(_MixerSound(session))
        except Exception as exc:  # The app closed in the meantime
            logger.debug("Skipped an app in the volume mixer: %s", exc)
    return sounds


class MediaPlayers:
    """Pauses and resumes players through Windows media controls, using a small helper."""

    def __init__(self) -> None:
        self._helper: subprocess.Popen[str] | None = None
        self._replies: queue.Queue[str] = queue.Queue()

    def start(self) -> None:
        self._replies = queue.Queue()
        self._helper = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PLAYER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        threading.Thread(
            target=self._read, args=(self._helper, self._replies), daemon=True
        ).start()

    @staticmethod
    def _read(helper: subprocess.Popen[str], replies: queue.Queue[str]) -> None:
        assert helper.stdout is not None
        for line in helper.stdout:
            replies.put(line.strip())

    def send(self, word: str, timeout_s: float = PLAYER_TIMEOUT_SECONDS) -> int:
        """Send pause, resume or forget; return how many players are now paused by Jarvis."""
        if self._helper is None or self._helper.poll() is not None:
            self.start()
        assert self._helper is not None and self._helper.stdin is not None
        try:
            self._helper.stdin.write(f"{word}\n")
            self._helper.stdin.flush()
            return int(self._replies.get(timeout=timeout_s))
        except (OSError, ValueError, queue.Empty):
            self.close()  # A late reply must not be taken for the next one
            raise

    def close(self) -> None:
        if self._helper is not None:
            self._helper.kill()
            self._helper = None


class MediaHush:
    """Mutes and pauses other apps between `hush()` and `release()`.

    The work happens on its own thread so that listening is never delayed. `saved_path` lists
    the apps muted right now, so they can be unmuted after a crash.
    """

    def __init__(
        self,
        saved_path: Path,
        *,
        players: Any = None,
        list_sounds: Any = list_app_sounds,
    ) -> None:
        self._saved_path = saved_path
        self._players = players if players is not None else MediaPlayers()
        self._list_sounds = list_sounds
        self._muted = self._load()
        self._paused_count = 0
        self._stay_paused = False
        self._players_down = False
        self._hushed = False
        self._released_at = time.monotonic()
        self._closing = False
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._failing: set[str] = set()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="jarvis-media-hush", daemon=True)
        self._thread.start()

    def hush(self) -> None:
        self._stay_paused = False
        self._players_down = False
        self._hushed = True
        self._wake.set()

    def release(self) -> None:
        if self._hushed:
            self._released_at = time.monotonic()
            self._hushed = False
            self._wake.set()

    def close(self) -> None:
        """Put everything back and stop."""
        self.release()
        self._closing = True
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=QUICK_RETRY_WINDOW_SECONDS)

    def request(self, action: str) -> str | None:
        """Apply a spoken play or pause to media that is only paused because Jarvis is busy.

        Returns "pause" or "play" when that settles the command, or None to handle it normally.
        """
        if not (self._hushed and self._paused_count):
            return None
        if action == "play_pause":
            action = "play" if self._stay_paused else "pause"
        if action in ("pause", "stop_media"):
            self._stay_paused = True
            return "pause"
        if action == "play":
            self._stay_paused = False
            return "play"
        return None

    def _run(self) -> None:
        with _com_scope():
            # Both are slow the first time, so get them ready before they are needed
            self._attempt("volume mixer", self._list_sounds)
            self._attempt(
                "media controls",
                lambda: self._players.send("forget", PLAYER_START_TIMEOUT_SECONDS),
            )
            while True:
                self._wake.clear()
                self.update()
                if self._closing and (not self._muted or self._retry_delay() != SCAN_SECONDS):
                    break
                self._wake.wait(self._retry_delay())
        self._players.close()

    def _retry_delay(self) -> float | None:
        if self._hushed:
            return SCAN_SECONDS
        if not self._muted:
            return None
        recent = time.monotonic() - self._released_at < QUICK_RETRY_WINDOW_SECONDS
        return SCAN_SECONDS if recent else SLOW_RETRY_SECONDS

    def update(self) -> None:
        """Bring every app in line with whether Jarvis is busy."""
        hushed = self._hushed
        if hushed or self._muted:
            self._attempt("volume mixer", lambda: self._update_sounds(hushed))
        if hushed:
            if not self._players_down:  # Try a failed helper again only next time
                self._attempt("media controls", lambda: self._tell_players("pause"))
                self._players_down = "media controls" in self._failing
        elif self._paused_count:
            word = "forget" if self._stay_paused else "resume"
            self._attempt("media controls", lambda: self._tell_players(word))
            self._paused_count = 0

    def _attempt(self, what: str, action: Any) -> None:
        """Run one half; a failure is logged once and never stops the other half."""
        try:
            action()
            self._failing.discard(what)
        except Exception as exc:
            if what not in self._failing:
                logger.warning("Could not quiet media through the %s: %r", what, exc)
            self._failing.add(what)

    def _tell_players(self, word: str) -> None:
        self._paused_count = self._players.send(word)

    def _update_sounds(self, hushed: bool) -> None:
        sounds = self._list_sounds()
        playing = {s.app for s in sounds if s.active} if hushed else set()
        to_mute = [s for s in sounds if s.app in playing and s.active and not s.muted]
        if new_apps := {s.app for s in to_mute} - self._muted:
            self._save(self._muted | new_apps)  # Saved first, in case of a crash
        for sound in to_mute:
            sound.set_muted(True)

        # A paused app is unmuted straight away: it is silent, and may come back as a new entry
        restored = {s.app for s in sounds} & self._muted - playing
        for sound in sounds:
            if sound.app in restored and sound.muted:
                sound.set_muted(False)
        if restored:
            self._save(self._muted - restored)

    def _save(self, muted: set[str]) -> None:
        self._muted = muted
        if muted:
            self._saved_path.write_text(json.dumps(sorted(muted)), encoding="utf-8")
        else:
            self._saved_path.unlink(missing_ok=True)

    def _load(self) -> set[str]:
        try:
            return {str(app) for app in json.loads(self._saved_path.read_text(encoding="utf-8"))}
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Could not read the list of muted apps: %s", exc)
            return set()
