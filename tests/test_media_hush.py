"""Media goes quiet while Jarvis is busy and comes back afterwards (no real audio)."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from backend.system_tools import media_focus, media_hush
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.media_hush import MediaHush


@dataclass
class _Sound:
    app: str
    active: bool = True
    muted: bool = False

    def set_muted(self, muted: bool) -> None:
        self.muted = muted


class _Players:
    """One player that supports Windows media controls."""

    def __init__(self) -> None:
        self.words: list[str] = []
        self.broken = False

    def send(self, word: str, timeout_s: float = 0) -> int:
        self.words.append(word)
        if self.broken:
            raise OSError("helper stopped")
        return int(word == "pause")


class _Desk:
    def __init__(self, folder: Path) -> None:
        self.sounds: list[_Sound] = []
        self.players = _Players()
        self.saved = folder / "muted_apps.json"
        self.hush = self.restart()

    def restart(self) -> MediaHush:
        self.hush = MediaHush(self.saved, players=self.players, list_sounds=lambda: self.sounds)
        return self.hush

    def busy(self) -> None:
        self.hush.hush()
        self.hush.update()

    def standby(self) -> None:
        self.hush.release()
        self.hush.update()


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    desk = _Desk(tmp_path)
    monkeypatch.setattr(media_focus, "_media_hush", desk.hush)
    return desk


def test_playing_apps_are_muted_and_put_back(desk: _Desk) -> None:
    vlc, idle, muted_by_user = _Sound("vlc"), _Sound("idle", active=False), _Sound("x", muted=True)
    desk.sounds = [vlc, idle, muted_by_user]
    desk.busy()
    assert (vlc.muted, idle.muted) == (True, False)
    late = _Sound("late")
    desk.sounds.append(late)
    desk.hush.update()
    assert late.muted

    desk.standby()
    assert not vlc.muted and not late.muted
    assert muted_by_user.muted  # Never touched
    assert desk.players.words == ["pause", "pause", "resume"]
    assert not desk.saved.exists()


def test_paused_app_is_unmuted_once_it_goes_silent(desk: _Desk) -> None:
    chrome = _Sound("chrome")
    desk.sounds = [chrome]
    desk.busy()
    chrome.active = False
    desk.hush.update()
    assert not chrome.muted


def test_muted_apps_are_put_back_after_a_crash(desk: _Desk) -> None:
    vlc = _Sound("vlc")
    desk.sounds = [vlc]
    desk.busy()
    desk.sounds = []  # Jarvis crashed, and the app was closed
    desk.restart().update()
    assert desk.saved.exists()
    desk.sounds = [vlc]  # Windows remembers the mute when the app opens again
    desk.hush.update()
    assert not vlc.muted and not desk.saved.exists()


@pytest.mark.parametrize("content", ["not json", "5"])
def test_damaged_saved_list_is_ignored(desk: _Desk, content: str) -> None:
    desk.saved.write_text(content, encoding="utf-8")
    desk.restart().update()


def test_one_half_failing_does_not_stop_the_other(desk: _Desk) -> None:
    vlc = _Sound("vlc")
    desk.sounds = [vlc]
    desk.players.broken = True
    desk.busy()
    desk.hush.update()
    assert vlc.muted
    assert desk.players.words == ["pause"]  # Not restarted again and again
    desk.standby()
    assert not vlc.muted


@pytest.mark.parametrize(
    ("commands", "ends_with"),
    [
        ([], "resume"),
        (["pause"], "forget"),
        (["stop_media"], "forget"),
        (["play_pause"], "forget"),
        (["play"], "resume"),
        (["pause", "play"], "resume"),
        (["next_track"], "resume"),
    ],
)
def test_spoken_media_commands_decide_what_happens_on_standby(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, commands: list[str], ends_with: str
) -> None:
    keys: list[int] = []
    monkeypatch.setattr(media_focus, "_send_virtual_key", keys.append)
    desk.busy()
    for command in commands:
        assert control_media_focus(command)["status"] == "ok"
    assert bool(keys) == (commands == ["next_track"])
    desk.standby()
    assert desk.players.words[-1] == ends_with


def test_commands_work_normally_when_nothing_was_paused(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[int] = []
    monkeypatch.setattr(media_focus, "_send_virtual_key", keys.append)
    monkeypatch.setattr(media_focus, "_get_media_playback_status", lambda: "paused")
    assert control_media_focus("play")["data"]["key_sent"] is True
    assert len(keys) == 1


def test_background_thread_puts_everything_back_on_close(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(media_hush, "_com_scope", nullcontext)  # CI has no Windows audio packages

    class _ClosingPlayers(_Players):
        def close(self) -> None:
            self.words.append("closed")

    vlc = _Sound("vlc")
    desk.sounds, desk.players = [vlc], _ClosingPlayers()
    hush: Any = desk.restart()
    hush.start()
    hush.hush()
    hush.close()
    assert not vlc.muted and not hush._thread.is_alive()
    assert desk.players.words[-1] == "closed"
