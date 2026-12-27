"""Asks once, in the terminal, what to call each Chrome profile."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from backend.db.repository import JarvisRepository
from backend.router.normalizer import normalize_transcript
from backend.system_tools.chrome import DEFAULT_PROFILE, PROFILE_FOLDER, chrome_data_folder


@dataclass(frozen=True)
class FoundProfile:
    folder: str
    label: str


def find_profiles() -> list[FoundProfile]:
    """Read the profile names Chrome shows on its start screen. Used only during setup.

    Email addresses are not read, and nothing found here is saved or sent.
    """
    state = json.loads((chrome_data_folder() / "Local State").read_text(encoding="utf-8"))
    found = []
    for folder, info in state["profile"]["info_cache"].items():
        if not PROFILE_FOLDER.fullmatch(folder):
            continue
        names = [str(info.get(key) or "") for key in ("name", "gaia_name")]
        shown = [name for name in dict.fromkeys(names) if name and "@" not in name]
        found.append(FoundProfile(folder, " / ".join(shown) or folder))
    return sorted(found, key=lambda profile: (len(profile.folder), profile.folder))


def set_up_chrome_profiles(repository: JarvisRepository) -> int:
    """Ask in the terminal for a nickname for each profile and for the default one."""
    try:
        return _ask_for_nicknames(repository)
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing changed.")
        return 1


def _ask_for_nicknames(repository: JarvisRepository) -> int:
    try:
        profiles = find_profiles()
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        print("Chrome's profile list could not be read.")
        return 1
    print("Give each profile a short name to say, such as 'work'. Press Enter to skip one.\n")
    chosen: dict[str, str] = {}
    for profile in profiles:
        while typed := input(f"  {profile.label}: ").strip():
            nickname = _as_heard(typed)
            if problem := _problem_with(nickname, chosen):
                print(f"    {problem}")
                continue
            chosen[nickname] = profile.folder
            break
    if not chosen:
        print("Nothing changed.")
        return 0
    first = next(iter(chosen))
    default = _as_heard(input(f"\nWhich one is the default? [{first}]: ")) or first
    while default not in chosen:
        default = _as_heard(input(f"Please type one of {', '.join(chosen)}: ")) or first
    repository.replace_chrome_profiles(chosen)
    repository.set_preference(DEFAULT_PROFILE, default)
    print(f"Saved {', '.join(chosen)}. The default is {default}. Restart Jarvis to use them.")
    return 0


def _as_heard(typed: str) -> str:
    """Write a name as Jarvis will hear it in "my work profile"."""
    return re.sub(r"^(?:my|the) ", "", normalize_transcript(typed))


def _problem_with(nickname: str, chosen: dict[str, str]) -> str | None:
    if nickname in chosen:
        return "You already used that name."
    if len(nickname.split()) > 3 or not re.fullmatch(r"[a-z0-9 ]+", nickname):
        return "Use one to three words, with letters and numbers only."
    if re.search(
        r"\b(?:default|chrome|profile|account|incognito|guest|private|and|then|also)\b", nickname
    ):
        return "Jarvis uses that word for something else."
    return None
