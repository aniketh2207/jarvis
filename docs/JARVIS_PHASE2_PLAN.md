# Jarvis phase 2: more capable, still safe

Based on the repo at commit 952b500. Jarvis currently has 7 tools: brightness, media, volume, performance status, app control, open workspace and read-only database. It has no timers, notes, web answers, screen understanding or routines.

## Rules for the agent (every task)
1. Read `rules.md` and `JARVIS_FIX_REPORT.md` first. Ask before editing `backend/router/` or `backend/system_tools/`.
2. One task per session. Small diff, tests for every new behavior, no real cloud calls in tests.
3. New tools default to local (₹0) and plain-text parsing before using the model.
4. Every tool declares a risk level (T-P1) and uses the existing confirmation gate for anything destructive.
5. Update the Result line when done, and say what you could not verify (especially Windows-only behavior).

## Order
P0, P1, P2, P3, P4, P5, P6, P7, P8, P9, P10. Do P1 before adding more tools.

| ID | Upgrade | Value | Risk |
|----|---------|-------|------|
| P0 | Fix CI (openwakeword tests) | Trustworthy tests | Low |
| P1 | Tool risk levels and audit log | Safety base for everything else | Low |
| P2 | Timers and reminders | High | Low |
| P3 | Quick notes and to-dos | High | Low |
| P4 | Routines ("study mode") | High | Medium |
| P5 | Evaluation set in CI | Catches regressions | Low |
| P6 | Streaming replies | Faster feel | Medium |
| P7 | Web-grounded answers | High | Cost, privacy |
| P8 | "What's on my screen?" | High | Privacy |
| P9 | Clipboard actions | Medium | Privacy |
| P10 | Spoken alerts | Medium | Annoyance |

---

## P0. Fix CI
**Problem:** CI installs no `openwakeword`, but two `test_phase1_pipeline.py` tests need it, so CI likely fails.
> Make those tests skip when `openwakeword` is not installed (pytest.importorskip), or add it to the CI install step if it installs cleanly on windows-latest. Make CI green and say which you chose and why.

**Result:** Done on 2026-12-23; CI is green on the pull request. Chose `pytest.importorskip("openwakeword")` in the two microphone-capture tests over installing it in CI, because the package does not ship its model files and CI would have to download them on every run. Tests: 63 passed in `.venv`; 61 passed, 2 skipped with `openwakeword` blocked. Trade-off: those two tests only run on a PC with `openwakeword` installed.

## P1. Tool risk levels and audit log
> Give every tool action a risk level: `read` (no change), `reversible` (volume, brightness, media) or `destructive` (closing apps, locking). Put the level in one registry, and make the confirmation gate and the model tool dispatch both use it, so new tools can't skip confirmation by accident. Log each tool call (time, tool, action, risk, confirmed or not, status) to SQLite with no transcript text, and show the last 5 in the HUD settings section. Add tests that a destructive action never runs without confirmation, from the fast path or the model.

**Result:** Done locally on 2026-12-23. `backend/system_tools/risk.py` holds every risk level and one checkpoint (`ToolRunner`) used by both the fast path and the model. Unlabelled actions are refused. Asks first: lock screen, close Chrome, Edge, Terminal or Notepad. VS Code and Cursor now close without asking (auto-save, user's choice; `rules.md` updated). Calls are logged to `tool_audit` with no transcript text, and the HUD settings show the last 5. `start_jarvis.ps1` now rebuilds the HUD program when its source is newer. Tests: 85 passed; HUD program rebuilt; list checked in a browser with sample data. Confirmed live by voice: close an app and lock the screen, each after a yes. Not verified: the list in the rebuilt desktop HUD.

## P2. Timers and reminders
> Add local timers: "set a timer for 10 minutes", "remind me to drink water in 30 minutes", "how long is left", "cancel the timer". Parse in the fast path, no model call. Store them in SQLite so they survive a restart. When one fires, wait until Jarvis is idle, then play a chime and speak it once. If I don't respond, repeat once after 60 s, then show it on the HUD only. Show active timers in the HUD. Tests for parsing ("1 hour 30 minutes", "half an hour"), restart recovery and not interrupting speech.

**Result:** Done locally on 2026-12-23. Timers and reminders are parsed in `backend/router/timer_commands.py` and run by `backend/system_tools/timers.py`, with no model call. They can also be edited, renamed and snoozed (user's request). Stored in the local `timers` table and deleted once answered or cancelled. A due timer is spoken only while Jarvis waits for the wake word, repeats once after 60 s, then stays on the HUD until clicked. The HUD shows a countdown under the sphere and a list in the panel. Tests: 135 passed; HUD program rebuilt; HUD checked in a browser with sample timers. Clock times ("at 5 pm") are not supported. Not verified: real mic and speakers, a timer firing over music, and the desktop HUD. After live testing (2026-12-23): two timers can be set in one sentence, and a finished timer stays available to snooze after another reply (only an acknowledgement removes it).

## P3. Quick notes and to-dos
> Add "note that ...", "add ... to my to-do list", "what are my to-dos", "mark ... done", "read my last note". Store in a local SQLite table, never sent to the model unless I explicitly ask Jarvis to summarize them. Add an `export_notes` command writing a Markdown file to a folder set in `.env`. Fast-path parsing first, model only for ambiguous phrasing. Include a retention setting like transcripts have.

**Result:** Done locally on 2026-12-23. Notes are parsed in `backend/router/note_commands.py`, run by `backend/system_tools/notes.py`, and kept in the local `notes` table. Notes handled locally stay out of the command history, action log and conversation memory. The model gets saved notes only for "summarize my notes", with no tools attached. For unusual phrasing the model can add a note or complete a to-do (`write_note`), so that one sentence does reach it and the history; it can never read notes. Export: "export my notes" or `--export-notes`, using `NOTES_EXPORT_DIR`. `NOTES_RETENTION_DAYS` defaults to 0 (keep). Tests: 160 passed. Not verified: real mic and speakers, and a real model summary. After live testing (2026-12-23): looser to-do wording, and close matches when marking one done. Third round: "summarize my notes" was refused because the model had been told it cannot read notes, so summaries now use their own instruction; "what are my notes" is read out locally. Fourth round: notes can be marked done like to-dos, with looser wording ("the library has been visited, mark that as completed").

## P4. Routines
> Add routines defined in `data/routines.json`, for example "study mode": open a named workspace, set volume and brightness, start media. A routine is a list of existing tool actions, each keeping its own risk level, so a destructive step still asks for confirmation. Say "run study mode" or "start my study routine". Report each step's result in one spoken sentence. Validate the file at startup with clear errors, and add an example file and tests.

**Result:** Done locally on 2026-12-23. `backend/system_tools/routines.py` reads and checks `data/routines.json`; `backend/router/fast_path.py` runs each step through the same risk checkpoint as a spoken command. A destructive step pauses the routine for a yes; any other answer ends it. A failed step is reported and the rest still runs. Mistakes in the file are logged at startup and only those routines are skipped. `data/routines.example.json` is the example; `data/routines.json` is ignored by git. The model cannot start routines. Also fixed: a second destructive request made while one was waiting lost its own confirmation. Tests: 193 passed. Not verified: routines on the real desktop, mic and speakers. After live testing (2026-12-23): close matches for misheard routine names. Listening was also improved for all commands: the mic stays on during the wake chime, the default speech model is `small.en` with a vocabulary hint, and `backend/router/corrections.py` repairs common mishearings. Second round: Jarvis remembers its own questions for one reply (`backend/router/answers.py`, 30 s), routines can be switched off, a partly failed routine is not an error, and closing any app asks first when the model requested it. 295 tests passed. Third round (user request): other apps are muted and paused until Jarvis is back on standby (`backend/system_tools/media_hush.py`, `QUIET_MEDIA`). Checked on Windows with a test sound and test player, not with VLC, Chrome or a real voice command. 315 tests passed. Fourth round: "Hey Jarvis" was drowned out by media, so the speakers' sound is now removed from the mic during standby (`backend/audio/echo_cancel.py`, `ECHO_CANCEL`). Measured on the real laptop speakers and mic: 15 to 19 dB removed after a few seconds; computer-generated "Hey Jarvis" mixed into that recording 10 dB below the media woke it 12 of 12 times, up from 0. Confirmed live by the user on 2026-12-23, including a Bluetooth speaker; over YouTube speech they still had to speak a bit louder than over music. 330 tests passed.

## P5. Evaluation set
> Create `tests/eval_commands.yaml` with 60+ utterances (including misheard ones like "more sleep jars" and noisy-transcript cases) and the expected route, tool and arguments, or "no action". Add a test that runs them through the router with the model mocked and reports accuracy per category. Add the real misheard phrases from my history as cases (redacted of anything private). CI fails if accuracy drops.

**Result:** Done on 2026-12-24. `tests/eval_commands.yaml` holds 80+ sentences in 12 categories, and `tests/test_eval_commands.py` runs them through the real routing code with the model, speech and PC actions faked. Accuracy per category is printed after every test run, and a category below its minimum (all 100%) fails CI. The first run found 11 misses, all fixed: "Okay, ..." before a command, "pause/play/stop the media", "Good work, take a break", and "take a break" heard as "take a fight". The user's command history was not used, because the repository is public and they were away to approve the wording; the misheard cases come from ones already in the tests plus made-up ones. PyYAML was added for tests only.

## P6. Streaming replies
> Measure first: log time from end of speech to first audio for local and model replies, and show p50 and p95 in settings. Then stream the model's reply, split into sentences, and begin text-to-speech on the first sentence while the rest generates. Keep timeouts, the cost cap, barge-in and conversation memory working. Report before and after numbers.

**Result:** Done on 2026-12-24. The time from captured speech to Jarvis's first word was already saved per command; its p50 and p95 (last 100 replies) are now in the HUD settings. History before this change: local 1.3 s / 4.3 s, AI 3.3 s / 7.4 s. Replies that use no tools (so far the notes summary) are spoken sentence by sentence while the rest is written (`backend/brain/streaming.py`). Requests that may use a tool are not, because early words could claim an action that then fails or needs a yes. Measured with real calls on a short summary, streaming made no difference (1.18 s before, 1.19 s after, 6 runs each); it only helps longer replies. The real gain came from keeping the connection to Google open and opening it when the wake word is heard: first question after a start 1.94 s to 0.93 s, later ones about 1.17 s to 0.86 s. Not verified: real speakers, barge-in during a streamed reply, and the new history numbers, which need everyday use.

## P7. Web-grounded answers
> Before coding, check the current price and limits for Gemini Google Search grounding on my configured model and report them to me. Then add grounding only for questions that need current information, using a keyword check first so most requests don't use it. Count grounded calls separately in the cost ledger with its own daily cap. Say aloud that the answer came from the web, with the source name when available. Make it off by default in `.env`.

**Result:** Done on 2026-12-24, on by default since 2026-12-27 (`WEB_ANSWERS`). Price checked first on Google's pricing page: 5,000 searches a month are free across Gemini 3 and newer, then $14 per 1,000, billed per search rather than per question; `gemini-3.5-flash-lite` is supported. Google does not allow search and Jarvis's own tools in one request, so a web question can only answer, never act. `backend/router/web_questions.py` picks these questions with a local keyword check, and a short reply such as "and tomorrow?" continues one. Jarvis ends with "That is from the web, according to ...", and if the model answered without looking it up, the answer is dropped and Jarvis says it could not confirm it (this happened in a real check). Web questions have their own daily cap (`WEB_DAILY_CAP`, 20), shown in the HUD settings, and their own columns in `cost_ledger`; older databases are updated on start. Checked with real questions; not checked by voice.

## P8. "What's on my screen?"
> Add a tool that captures the active window or screen only when I ask ("what's on my screen", "explain this error"). Show a clear HUD indicator while capturing, send the image to the model, never write it to disk, and exclude it from conversation memory. Downscale to keep cost low. Add a setting to disable it and a confirmation the first time per session.

**Result:** Done on 2026-12-24. "What's on my screen" sends the monitor in use, and "explain this error" sends the active window (`backend/system_tools/screen.py`, `backend/router/screen_questions.py`). Jarvis asks before the first picture after each start; `SCREEN_QUESTIONS=false` switches it off. The picture is shrunk to at most 1,600 pixels, kept in memory only, and neither it nor the answer goes into conversation memory. The HUD bar turns red and shows "SCREEN > CLOUD" from before the picture is taken until the reply ends. No new packages. A real request with a made-up error picture was answered correctly for about 0.04 rupees; real captures worked at about 80 ms, but no picture of the user's screen was sent or viewed. Not verified: by voice, with several monitors, and the indicator in the desktop HUD.

## P9. Clipboard actions
> Add "summarize my clipboard", "read my clipboard" and "rewrite my clipboard more formally". Only read the clipboard on request, truncate to a safe length, and show on the HUD that the clipboard was sent to the cloud model. If it looks like a password or key, refuse and say why.

**Result:** Done on 2026-12-24 (`backend/system_tools/clipboard.py`, `backend/router/clipboard_commands.py`). "Read" is spoken without the model (up to 600 characters; the words do go to Google to become speech). "Summarize" sends up to 8,000 characters. "Rewrite", "translate" or "fix the grammar in" sends up to 4,000 and puts the new text on the clipboard; "restore my clipboard" undoes it, and nothing is replaced if the reply was cut short or something else was copied meanwhile. The clipboard is read only on request and stays out of the history and conversation memory. The HUD bar turns red and shows "CLIPBOARD > CLOUD". Passwords, keys and card numbers are refused, as is anything a password manager marked private; this is a best guess and can miss a simple password such as a plain word. Checked with a real, separate Windows clipboard and real requests on made-up text. Not verified: by voice, and with the user's own password manager.

## P10. Spoken alerts
> Optional proactive alerts, off by default: battery under 15% unplugged, disk under 10 GB, and finished timers (P2). Speak only when idle, at most once per hour per alert, never during a follow-up window, and obey a quiet hours setting. Tests for cooldowns and quiet hours.

**Result:** Done on 2026-12-24, on by default since 2026-12-27 (`SPOKEN_ALERTS`; `backend/system_tools/alerts.py`). Says when the battery is under 15% and unplugged, or the Windows drive has under 10 GB free. Checked every 30 s only while Jarvis waits for the wake word, so an alert cannot interrupt a command, reply or follow-up window; each is said at most once an hour (counted from each start) and never in `QUIET_HOURS` (default 22:00-07:00). Finished timers were already spoken since P2. They stay on and ignore quiet hours, because the user set them on purpose. Not verified: a real low battery or full disk, mic and speakers.

## P11. Fixes from the P5 to P10 live test
> Media stays paused after "play the media", the weather assumes New York, "open settings" is refused, and live facts are sometimes made up.

**Result:** Done on 2026-12-24. Media only plays on standby, so after "play the media" Jarvis now replies and goes straight there instead of listening for a follow-up. "My location is ..." is saved in the local database (`backend/router/location_commands.py`) and sent only with a web question about where the user is; without one, Jarvis asks for the place instead of letting the search guess. Settings was not in the list of allowed apps; it opens through its `ms-settings:` link. Box office questions and follow-ups starting with "or" use the web, and the model is told never to state live facts it did not look up. In 24 real web questions the model skipped the search once, so Jarvis now asks once more before giving up. Not verified: by voice.

**Follow-up:** On 2026-12-25, after a voice test. The saved place is also used for "so, what is the weather currently?" and "the weather to my location", which had been answered for another city. "Watch my screen" says watching is not possible yet and offers one look, asking every time. The HUD showed AI, web and screen as off when the project comes from the gcloud login. Not verified: by voice, and on the HUD.

**Follow-up:** On 2026-12-27. "Never state live facts" also made Jarvis refuse settled ones, such as how far away the Moon is. The base instruction now says to answer settled general knowledge and refuse only facts that keep changing. Checked with 19 real requests: all 9 settled questions were answered correctly and 7 of 8 changing ones were refused; the men's 100 m world record was still answered from memory. Not verified: by voice.

## P12. Edit, delete and undo notes
> Delete notes and to-dos by words, number or "those two", always after a yes. Edit them, add to them, and undo the last change. All local.

**Result:** Done on 2026-12-24 (`backend/router/note_commands.py`, `backend/system_tools/notes.py`). Notes and to-dos can be picked by words, number, "last", or "those two" right after Jarvis read them out or summarized them. Deleting reads them back and waits for a yes; several matches ask "which one?" first. "Change the bank note to 4 pm" changes only the time when the note has exactly one, and otherwise replaces the text; Jarvis says the new text aloud. "Undo that" reverses the last add, edit, done mark or delete for five minutes, from a copy kept in memory only. The model still cannot read, change or delete notes. Not verified: by voice.

## P13. Screen follow-up questions
> Keep the last picture in memory for about two minutes, so "what does the second line say?" works without a new one. Add "copy that error", which puts text from the screen on the clipboard.

**Result:** Done on 2026-12-25. The last picture stays in memory for two minutes (`PictureMemory` in `backend/system_tools/screen.py`) and follow-ups send it again, with the red HUD bar on and without asking twice. Keeping the picture rather than a transcript means one misread cannot affect every later answer. "The second line" works for the whole two minutes; "how do I fix it?" only right after a screen question, so other conversations are not taken over. "Copy that error" puts the exact text on the clipboard; missing text, a cut-off reply, a likely password or a clipboard changed meanwhile leave it alone, and "restore my clipboard" undoes it. Checked with the real model on a made-up error picture: the copied text matched exactly, for about 0.04 rupees a question. Not verified: by voice, on real screens, with the PC locked, and the red bar on the desktop HUD.

## P14. Watch Mode
> A built-in routine started with "start watch mode", with what to look for ("tell me when the download finishes"). Asks once, then compares pictures of the active window on the PC every few seconds and sends one to the model only when something changed. Speaks only on a match. Ends on "stop watch mode", when done, or after a time limit. Has its own daily picture limit, keeps the red HUD bar on, and never writes a picture to disk. Do P13 first.

**Result:** Built on 2026-12-27 (`backend/system_tools/watch.py`, `window_picture.py`, `backend/router/watch_commands.py`). "Watch my screen and tell me when the download finishes" pins the window in front and asks before every watch; "start watch mode" asks what to look for. Pictures are compared on the PC every 5 s and one is sent only after a change, at most every 30 s, for up to 30 minutes and 60 pictures a day (`WATCH_DAILY_PICTURES`, about ₹0.05 each, not counted in the normal daily cap). It speaks once, on standby, and stops. It is a command of its own rather than a routine, because it needs permission and a window. Another tab, a hidden window or a locked PC pauses it and nothing is sent; Jarvis says so once and goes on by itself. Found while building: Chrome stops drawing a window that is fully covered, so a strip must stay visible (a full-screen video hides it too), and a minimized window cannot be watched. A page that changes its own title a lot ("Building" to "Build passed") also pauses it. Checked with a real Chrome window on a made-up page, the real model (23 of 24 made-up pictures judged right) and computer-made speech. Not verified: the user's own voice, other apps' windows, a locked PC, several monitors, the label on the HUD.

## P15. Chrome with profiles
> Open Chrome, well-known sites, searches and new tabs in the Chrome profile I name, or in a default one I can change by voice. No clicking, typing or reading pages.

**Result:** Done on 2026-12-25 (`backend/system_tools/chrome.py`, `backend/router/chrome_commands.py`). `--setup-chrome` asks in the terminal for a nickname for each profile and for the default; it reads the profile names from Chrome's own list, not the email addresses, and saves only nicknames and folder names in the local database. "Open Chrome" then uses the default everywhere, also in routines. Sites come from a fixed list, search words are encoded into a fixed address, and Chrome is started without a shell. A profile folder that no longer exists is refused, because Chrome would create a new profile. Search words are left out of the history. "Search the web for ..." is still answered aloud. "Close Chrome" closes every profile, after asking. Not verified: by voice, and with the user's real profiles.

---

## Real-device checks
- [ ] Timer fires while music is playing and while Jarvis is mid-reply
- [ ] Routine runs correctly, and a destructive step still asks
- [ ] Screen capture indicator shows, and nothing is stored
- [ ] Grounded answer is labeled and counted separately in cost
