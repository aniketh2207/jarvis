"""Opens Chrome in the user's chosen profile: a window, a well-known site or a search."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

from backend.db.repository import JarvisRepository
from backend.system_tools.apps import ALLOWED_APPS, resolve_executable
from backend.system_tools.contracts import make_result
from backend.system_tools.workspace import launch_win32_no_focus

DEFAULT_PROFILE = "chrome_profile"  # The preference that holds the default nickname
NEW_TAB_URL = "https://www.google.com/"  # Chrome does not open its own new tab page on request
MAX_QUERY_CHARS = 300
PROFILE_FOLDER = re.compile(r"Default|Profile \d{1,4}")

# Only these addresses can be opened. The key is how Jarvis says the name.
SITES: dict[str, tuple[str, tuple[str, ...]]] = {
    "YouTube": ("https://www.youtube.com/", ()),
    "YouTube Music": ("https://music.youtube.com/", ()),
    "Gmail": ("https://mail.google.com/", ("google mail", "mail", "email", "my email", "my mail", "my inbox")),
    "Google": ("https://www.google.com/", ()),
    "Google Drive": ("https://drive.google.com/", ("drive", "my drive")),
    "Google Docs": ("https://docs.google.com/document/", ("docs",)),
    "Google Sheets": ("https://docs.google.com/spreadsheets/", ("sheets",)),
    "Google Calendar": ("https://calendar.google.com/", ("calendar", "my calendar")),
    "Google Maps": ("https://www.google.com/maps", ("maps",)),
    "Google Photos": ("https://photos.google.com/", ()),
    "Google Meet": ("https://meet.google.com/", ()),
    "Google Classroom": ("https://classroom.google.com/", ("classroom",)),
    "Gemini": ("https://gemini.google.com/", ()),
    "ChatGPT": ("https://chatgpt.com/", ()),
    "Claude": ("https://claude.ai/", ("claude ai",)),
    "GitHub": ("https://github.com/", ()),
    "Stack Overflow": ("https://stackoverflow.com/", ()),
    "LeetCode": ("https://leetcode.com/", ()),
    "LinkedIn": ("https://www.linkedin.com/", ()),
    "WhatsApp": ("https://web.whatsapp.com/", ("whatsapp web",)),
    "Instagram": ("https://www.instagram.com/", ()),
    "Facebook": ("https://www.facebook.com/", ()),
    "Reddit": ("https://www.reddit.com/", ()),
    "X": ("https://x.com/", ("twitter",)),
    "Netflix": ("https://www.netflix.com/", ()),
    "Prime Video": ("https://www.primevideo.com/", ("amazon prime",)),
    "Spotify": ("https://open.spotify.com/", ()),
    "Amazon": ("https://www.amazon.in/", ()),
    "Flipkart": ("https://www.flipkart.com/", ()),
    "Wikipedia": ("https://www.wikipedia.org/", ()),
    "Notion": ("https://www.notion.so/", ()),
}
SITE_NAMES: dict[str, str] = {
    alias.lower().replace(" ", ""): name
    for name, (_url, aliases) in SITES.items()
    for alias in (name, *aliases)
}

SearchPlace = Literal["Google", "YouTube"]
_SEARCH_URLS: dict[SearchPlace, tuple[str, str]] = {
    "Google": ("https://www.google.com/search?", "q"),
    "YouTube": ("https://www.youtube.com/results?", "search_query"),
}


def search_url(query: str, place: SearchPlace = "Google") -> str:
    """Return a results page address; the words are encoded, so they cannot change it."""
    address, name = _SEARCH_URLS[place]
    return address + urlencode({name: query[:MAX_QUERY_CHARS]})


def chrome_data_folder() -> Path:
    return Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data"))


def open_chrome(
    repository: JarvisRepository, action: str, what: str, *, profile: str | None, url: str = ""
) -> dict[str, Any]:
    """Open `url`, or just a window, in the profile with this nickname (None: Chrome decides)."""
    name = f"chrome_{action}"
    arguments: list[str] = []
    if profile is not None:
        folder = repository.list_chrome_profiles().get(profile, "")
        # Chrome would silently create a new profile for a folder that is not there
        if not PROFILE_FOLDER.fullmatch(folder) or not (chrome_data_folder() / folder).is_dir():
            message = f"I can't find your {profile} profile in Chrome any more, sir."
            return make_result("error", name, message)
        arguments.append(f"--profile-directory={folder}")
    executable = resolve_executable(ALLOWED_APPS["chrome"])
    if executable is None:
        return make_result("error", name, "I couldn't find Chrome on this PC, sir.")
    if url:
        arguments.append(url)
    try:
        # No shell is involved; list2cmdline only adds the quotes Windows needs
        launch_win32_no_focus(executable, subprocess.list2cmdline(arguments), minimized=False)
    except OSError:
        return make_result("error", name, "Chrome wouldn't start, sir.")
    where = f" in your {profile} profile" if profile is not None else ""
    return make_result("ok", name, f"Opening {what}{where}, sir.")


def open_default_profile(
    operation: str, app: str, repository: JarvisRepository
) -> dict[str, Any] | None:
    """Open Chrome in the default profile; None when this is not about that."""
    if (operation, app) != ("open", "chrome"):
        return None
    profile = default_profile(repository)
    return open_chrome(repository, "open", "Chrome", profile=profile) if profile else None


def default_profile(repository: JarvisRepository) -> str | None:
    saved = repository.get_preference(DEFAULT_PROFILE)
    return saved if saved in repository.list_chrome_profiles() else None
