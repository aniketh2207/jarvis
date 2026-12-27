# Jarvis v1

Windows 11 voice-first desktop assistant built around a single-stream audio capture pipeline, a zero-cost deterministic Fast-Path router, Vertex AI tool calling, Google Cloud Chirp 3: HD speech synthesis, and an optional always-on-top Tauri + React floating orb HUD.

## Architecture

```
Microphone (16 kHz mono PCM, single stream)
  └─ WakeWordSession (openWakeWord "Hey Jarvis" or Porcupine "Jarvis" + Silero VAD)
       └─ SpeechToText (Faster-Whisper or NVIDIA Parakeet ONNX; RAM scrubbed after transcribe)
            ├─ Local Fast-Path (₹0, <50 ms): volume, brightness, media, workspaces, apps, status, confirmations
            └─ Smart Path (Vertex AI Gemini, thinking_level=minimal, 4-turn RAM memory, daily cap)
                 └─ ToolExecutor (strict JSON envelopes, Python-enforced confirmation gate)
                      └─ Chirp 3: HD TTS (streaming PCM to speakers, zero audio saved to disk)
                           └─ SQLite (WAL mode): interactions, workspaces, cost_ledger
                                └─ Local FastAPI/WebSocket daemon (loopback only) ↔ Tauri/React HUD
```

## Setup

### 1. Python backend (Windows 11)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Google Cloud authentication

Jarvis uses **Application Default Credentials (ADC)** for both Vertex AI and Cloud Text-to-Speech (Chirp 3: HD):

```powershell
gcloud auth application-default login
gcloud config set project YOUR_GCP_PROJECT_ID
```

Ensure the **Vertex AI API** and **Cloud Text-to-Speech API** are enabled in your GCP project.

### 3. Environment configuration (`.env`)

Copy `.env.example` to `.env` and fill in your values (never commit `.env`):

```powershell
Copy-Item .env.example .env
```

Key settings:
- `GOOGLE_CLOUD_PROJECT`: your GCP project ID.
- `VERTEX_MODEL`: defaults to `gemini-3.5-flash-lite` (`thinking_level=minimal`).
- `VERTEX_DAILY_CAP`: daily request circuit breaker (default `100`, reset by local calendar day).
- `STT_MODEL`: default `small.en`, which also receives a list of Jarvis words and your routine names.
- `STT_DEVICE`: `cuda` (default, <1.2 GB VRAM) or `cpu` fallback.
- `SPEECH_START_TIMEOUT_S`: seconds after the wake chime to start speaking (default `2.5`).
- `BARGE_IN_ENABLED`: allow interrupting spoken replies with the wake word on the single mic stream (default `true`; set `false` if loud speakers self-trigger).
- `QUIET_MEDIA`: mute and pause other apps whenever Jarvis is not on standby (default `true`).
- `ECHO_CANCEL`: remove the speakers' sound from the mic while waiting for the wake word (default `true`; it needs a few seconds of media to learn the room).
- `TRANSCRIPT_RETENTION_DAYS`: older transcript/error text is redacted at startup while preserving `cost_ledger` totals (default `30`).
- `NOTES_EXPORT_DIR`: folder for "export my notes" and `--export-notes` (empty turns exporting off).
- `NOTES_RETENTION_DAYS`: delete notes and finished to-dos after this many days (default `0`, keep them; open to-dos always stay).
- `WEB_ANSWERS`: look up news, weather, prices and similar questions with Google Search (default `true`). 5,000 searches a month are free, then $14 per 1,000. `WEB_DAILY_CAP` limits web questions per day (default `20`).
- `SCREEN_QUESTIONS`: allow "what's on my screen" (default `true`; Jarvis still asks the first time after each start).
- `WATCH_DAILY_PICTURES`: most pictures Watch Mode may send per day (default `60`, about ₹0.05 each). They do not count toward `VERTEX_DAILY_CAP`.
- `SPOKEN_ALERTS`: say when the battery is under 15% and unplugged or the Windows drive has under 10 GB free (default `true`), at most once an hour each and never in `QUIET_HOURS` (default `22:00-07:00`). Timers always ring.
- `HUD_WS_HOST` / `HUD_WS_PORT`: loopback-only WebSocket bind address (default `127.0.0.1:8765`; non-loopback hosts are rejected).

## Running

```powershell
# CLI voice loop
python -m backend.main

# Daemon mode (voice loop + local WebSocket server for HUD)
python -m backend.main --daemon

# One-shot text command (no microphone needed)
python -m backend.main --text "check battery and ram usage"

# Monthly cost & Chirp 3: HD free-tier report
python -m backend.main --cost-report

# Manage allowlisted workspaces
python -m backend.main --add-workspace myproj "C:\path\to\project"
python -m backend.main --list-workspaces

# Name your Chrome profiles and choose the default
python -m backend.main --setup-chrome

# List microphone input devices
python -m backend.main --list-devices
```

### Routines (optional)

Copy `data/routines.example.json` to `data/routines.json`, edit it, and restart Jarvis. Mistakes in the file are listed at startup, and only the routines containing them are skipped.

A routine is a list of steps run in order:

| `tool` | `action` | Also needs |
| --- | --- | --- |
| `volume` | `set`, `increase`, `decrease`, `mute`, `unmute` | `level` (0 to 100), except for mute and unmute |
| `brightness` | `set`, `increase`, `decrease` | `level` (0 to 100) |
| `media_focus` | `play`, `pause`, `play_pause`, `next_track`, `prev_track`, `stop_media`, `focus_assist`, `lock_screen` | |
| `workspace` | `open` | `target`: a registered workspace |
| `apps` | `open`, `close` | `target`: an allowlisted app |

A step that would normally ask first, such as closing Chrome, still asks. Any answer other than yes stops the routine there.

### Floating HUD (optional)

```powershell
cd hud
npm install
npm run build        # TypeScript check + Vite bundle
npm run tauri dev    # Launch floating Tauri HUD
```

Click the core to talk, drag it to move it and Ctrl+scroll to resize it. Right-click it for details, settings, full screen and closing the HUD. Full screen is a control centre with usage limits, timers, notes, to-dos, spending, abilities and recent activity around the core; Esc closes it. The colors (Cyan, Blue, Ember or Ice) can be changed in either place. Windows leaves it out of screenshots and screen sharing, so your notes are never sent with a question about the screen.

The HUD window intentionally uses `focus: false` and `WS_EX_NOACTIVATE` so it never steals focus from active apps.

## Example Voice Commands

- **Volume:** "set volume to 40", "volume up by 15", "mute", "unmute"
- **Brightness:** "set brightness to 60", "increase brightness", "dim screen" (multi-monitor step preserves each monitor's own offset)
- **Media:** "play", "pause", "play pause", "next track", "previous track", "stop music"
- **Apps & Workspaces:** "open notepad", "open jarvis workspace", "close Chrome" (destructive actions require direct yes/no confirmation within 8 seconds)
- **Timers & reminders:** "set a timer for 10 minutes", "remind me to drink water in 30 minutes", "how long is left", "add 5 minutes to the timer", "change the timer to 20 minutes", "rename the timer to pasta", "snooze", "cancel the timer"
- **Notes & to-dos:** "note that the wifi code changed", "add buy milk to my to-do list", "what are my to-dos", "mark buy milk done" (also finds notes), "what are my notes", "read my last note", "export my notes", "summarize my notes", "delete the bank note" (asks first), "remove those two notes", "change 3 pm to 4 pm in the bank note", "add bring cash to my last note", "undo that" (for 5 minutes)
- **Web answers (when switched on):** "my location is Hyderabad", "what's the weather", "what's the weather in Pune", "what's the latest news", "look up ..."
- **Chrome:** "open YouTube in my work profile", "open Gmail", "search Chrome for flights", "search YouTube for lofi", "open a new tab", "use my work profile by default", "what are my profiles" (run the setup below first)
- **Screen:** "what's on my screen", "explain this error", then for two minutes "what does the second line mean?" or "how do I fix it?"; "copy that error" (the text is read from a picture, so check it). "This error" always takes a new picture
- **Watch Mode:** click a window, then "watch my screen and tell me when the download finishes", "are you still watching?", "stop watch mode". It asks every time, tells you once and stops, at the latest after 30 minutes. Leave at least a strip of the window showing: browsers stop drawing when they are fully covered, also by a full-screen video. If you switch tabs, it pauses until you are back
- **Clipboard:** "read my clipboard", "summarize my clipboard", "rewrite my clipboard more formally", "restore my clipboard"
- **Routines:** "run study mode", "start my study routine", "switch off study mode" (puts volume and brightness back), "what routines do I have"
- **Status:** "system status", "cpu usage", "check battery and ram usage"
- **Compound / open-ended:** routed to Vertex AI with the last 4 text exchanges (2-minute idle expiry, RAM only)

## Safety & Privacy Guardrails

- Every tool action has a risk level (`read`, `reversible`, `destructive`) in `backend/system_tools/risk.py`; actions without one are refused.
- Destructive actions (locking the screen, deleting notes, closing a browser, Terminal or Notepad) use a Python-only confirmation gate that the LLM cannot bypass. Confirmations apply strictly to the reply immediately following the question.
- No raw microphone, speaker or TTS audio is ever written to disk.
- No LLM-generated strings are ever passed to shell commands or PowerShell.
- Timers and reminders are stored only in the local database and deleted once answered or cancelled. A finished one is spoken when Jarvis is idle, repeated once after 60 seconds, then shown on the HUD until dismissed. Reminder words are sent to Google Cloud to be spoken.
- While Jarvis is listening, thinking or speaking, every app making sound is muted and players that support Windows media controls are paused (others, such as VLC, keep playing silently). This includes calls. Both are undone on standby. Muted apps are listed in `data/muted_apps.json` for that moment so they can be unmuted after a crash.
- Your saved location stays in the local database. It is sent to Google only with a web question that needs it, such as "what's the weather".
- Only the web addresses listed in `backend/system_tools/chrome.py` can be opened. Setting up Chrome reads its profile names, not email addresses, and saves only your nicknames and the folder names in the local database. Chrome search words are left out of the command history.
- Notes and to-dos stay in the local database and out of the command history. The AI model sees them only when you say "summarize my notes". Reading them aloud sends those words to Google Cloud Text-to-Speech.
- "What's on my screen?" sends one picture to the AI model, only when you ask. It stays in memory for two minutes for follow-up questions, which send it again, and is dropped sooner if you ask with the PC locked. It is never saved, and a red label under the HUD shows whenever it is sent.
- Watch Mode sends pictures of the one window you were in when you asked, at most every 30 seconds and only when it changed. Nothing is sent while another tab is showing or the PC is locked. The pictures are never saved, and the red label stays on the whole time.
- The clipboard is read only when you ask. Text that looks like a password, key or card number is refused, but a simple password can be missed.
- Tool calls are logged to the `tool_audit` table (tool, action, risk, confirmed, status) with no transcript text.
- Old transcript text is redacted after `TRANSCRIPT_RETENTION_DAYS` without deleting rows needed for cost accounting.
- The local daemon refuses non-loopback bind addresses and clamps `/recent` limits to `1-50`.

## Running Tests

```powershell
python -m pytest -q
```

Tests mock cloud APIs and never make real Google Cloud calls. Audio modules import `sounddevice` lazily so tests can import cleanly on systems without PortAudio, and Windows-only runtime behavior is skipped off Windows.
