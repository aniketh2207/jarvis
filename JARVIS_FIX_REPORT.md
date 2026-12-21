# Jarvis Fix Report

**Base commit:** `918f109`
**Date:** 2026-12-21
**Automated test results:**
- Python (`python -m pytest -q`): **63 passed in 6.45s** (up from 44 baseline; no real Google Cloud calls)
- HUD frontend (`cd hud && npm run build`): **passed** (`tsc && vite build`, 451ms)
- HUD Rust core (`cd hud/src-tauri && cargo test --lib`): **1 passed, 0 failed** (`sphere_anchor_keeps_center_fixed_across_scales`)

> **Important honesty note:** Every code fix below passed automated unit/build tests on Windows 11, but items that need a live microphone, speakers, playing music app, dual physical monitors, or visual screen inspection are clearly marked as **needs manual check**.

---

## Quick Status Table

| ID | Issue | Status | Verified by |
|----|-------|--------|-------------|
| T1 | Stray "Okay" could confirm a pending close | Fixed | Unit tests (fast-path + model-created) |
| T2 | One STT/TTS/mic error could kill the voice loop | Fixed | Unit tests (STT fail, TTS fail, 5x mic reopen fail) |
| T3 | Only 1.1 s to start speaking after the chime | Fixed | Config & `WakeWordSession` default tests |
| T4 | No short-term conversation memory | Fixed | Unit tests (order, 4-turn limit, 2-min expiry, no tool payloads) |
| T5 | Sphere clicks while busy stayed queued | Fixed | WebSocket test + voice-loop stale-trigger test |
| T6 | `pointercancel` acted like a click; no keyboard/reduced motion | Fixed | TypeScript + Vite build (see focus caveat below) |
| T7 | "Play" and "pause" both sent a blind toggle key | Fixed | Mocked SMTC state tests + Windows WinRT probe (live player check pending) |
| T8 | No request timeouts on Vertex AI or Text-to-Speech | Fixed | Simulated timeout tests (both recover to idle) |
| T9 | Non-loopback host allowed; `/recent` limit unbounded | Fixed | Config rejection + `/recent` clamp tests |
| T10 | Transcripts stored forever | Fixed | Redaction test confirming `cost_ledger` totals stay intact |
| T11 | Expanded HUD panel was cluttered and confusing | Fixed | TypeScript + Vite build (visual check at 70%/100%/160% pending) |
| T12 | Resizing the HUD drifted the sphere position | Fixed | Rust unit test confirming 0 px drift from 50%–180% |
| T13 | Brightness step copied monitor 1's level to all monitors | Fixed | Mocked two-monitor increase/decrease + clamping test |
| T14 | Cached-token price mismatch (`.env.example` vs code) | Fixed | Verified against Vertex AI docs; all files aligned to `$0.03` |
| T15 | Daily Vertex cap reset at 5:30 am IST (UTC midnight) | Fixed | IST midnight boundary test |
| T16 | Can't interrupt Jarvis while speaking | Fixed | Unit tests (wake-only mode, blanking/threshold/hit gating, TTS cutoff, immediate capture) — live speaker check pending |
| T17 | No README, no CI, PortAudio required just to import | Fixed | Subprocess import test without `sounddevice`, README, GitHub Actions YAML |

---

## Detailed Breakdown (What Was Broken → What Was Fixed)

### T1. Accidental Confirmation (Critical)
- **What was broken:** After asking to close an app (like VS Code) or lock the screen, Jarvis left the confirmation active for 30 seconds even if you said an unrelated command in between. Saying a casual "okay" or "yeah" afterwards could accidentally close VS Code or lock the PC.
- **What was fixed:**
  - Confirmation now applies **only to the reply immediately following the question**.
  - Kept strictly the 10 approved confirmation words: `"yes"`, `"yeah"`, `"yep"`, `"ok"`, `"okay"`, `"sure"`, `"confirm"`, `"do it"`, `"go ahead"`, and `"close it"` (`"close it"` only confirms `app_close`, never `lock_screen`).
  - Both fast-path and model-created confirmations ask a short question: `"Close VS Code? Yes or no."` / `"Lock the screen? Yes or no."`
  - Jarvis waits up to **8 seconds** for the answer (even if `FOLLOW_UP_WINDOW_S` is shorter or `0`).
  - Reply rules:
    - **Yes word:** runs the pending action.
    - **No / cancel / negated confirm phrase** (e.g., `"Confirm do not close it"`): cancels immediately.
    - **Another command** (fast-path match or sentence with 3+ words): cancels the pending action and handles the new command normally.
    - **Unclear 1–2 words:** asks once more; a second unclear reply cancels.
    - **Silence / empty transcript:** cancels immediately and returns to standby.
  - Matching stays 100% deterministic in Python; the model can never confirm an action.
- **Files changed:** `backend/router/fast_path.py`, `backend/main.py`, `tests/test_phase2_router_and_tools.py`
- **How it performed:** All 8 scenarios in `test_confirmation_gate_direct_reply_only_and_strict_words` and `test_model_created_confirmation_uses_short_question_and_silence_cancels` passed.

---

### T2. Voice Loop Crash Recovery (High)
- **What was broken:** An unexpected error during speech-to-text, microphone reads, or fast-path text-to-speech could crash the entire voice loop until you restarted Jarvis.
- **What was fixed:**
  - Wrapped each wake turn and each follow-up turn in `run_voice_loop` so exceptions are logged, a HUD error toast is shown, any pending confirmation is cancelled, the mic is guaranteed to stay unmuted, and listening resumes.
  - Wrapped fast-path and dismissal TTS calls in `process_transcript` so TTS errors log cleanly to SQLite, unmute the mic, show a HUD toast, and return to idle.
  - If the microphone stream fails (`PortAudioError` / `OSError`), Jarvis attempts to reopen it with backoff (`0.5s, 1s, 2s, 4s, 8s`, max **5 tries**). If all 5 fail, it sets `voice_loop_alive=false`, saves the error message, and shows a `"Microphone Lost"` HUD toast.
- **Files changed:** `backend/main.py`, `backend/audio/stream.py`, `tests/test_phase1_pipeline.py`
- **How it performed:** Tested with a failing STT turn, a failing TTS turn, and a permanently broken microphone stream. The loop recovered and completed subsequent commands on STT/TTS errors, and tried exactly 5 reopens before reporting `voice_loop_alive=false`.

---

### T3. Speech Start Timeout (High)
- **What was broken:** You only had **1.1 seconds** after the chime to start speaking, otherwise it counted as a wake with no command.
- **What was fixed:** Raised the default `SPEECH_START_TIMEOUT_S` from `1.1` to **`2.5` seconds** in `backend/config.py`, `.env.example`, and `WakeWordSession.__init__`.
- **Files changed:** `backend/config.py`, `.env.example`, `backend/audio/wake_word.py`, `tests/test_config.py`
- **Note:** No `.env` file was present in the repo root. If you keep a local `.env` somewhere else, update `SPEECH_START_TIMEOUT_S=2.5` there too so it doesn't override the new default.

---

### T4. Short-Term Conversation Memory (High)
- **What was broken:** Every Vertex AI call only saw the latest sentence, so follow-up questions like "what about yesterday?" or "undo that" lacked context.
- **What was fixed:**
  - Added an in-RAM-only `ConversationMemory` buffer holding the last **4 user/assistant plain-text pairs**, expiring automatically after **2 minutes (120 s)** of idle time.
  - Fast-path exchanges are recorded too (so cloud follow-ups know what a local command just did).
  - Raw tool call arguments and tool result payloads are **never** stored in memory.
  - Cost logging (`cost_ledger`) is completely unchanged.
- **Files changed:** `backend/brain/vertex_client.py`, `backend/main.py`, `tests/test_phase1_pipeline.py`
- **How it performed:** Tests verified chronological order, the 4-pair cap, expiry after >120 s idle, fast-path recording, exclusion of raw tool payload strings, and unchanged cost logging counts.

---

### T5. Queued Sphere Clicks (Medium)
- **What was broken:** Clicking the sphere while Jarvis was speaking or thinking set `manual_trigger_event`, which fired later once Jarvis returned to wake-word waiting.
- **What was fixed:**
  - WebSocket `/ws` now ignores `trigger_listen` whenever HUD state is not `"idle"` and responds with `{"type": "ack", "action": "trigger_listen", "accepted": false, "reason": "busy"}`.
  - `run_voice_loop` also clears `manual_trigger_event` right before waiting for the wake word, preventing edge-case races.
- **Files changed:** `backend/daemon.py`, `backend/main.py`, `tests/test_phase3_daemon.py`, `tests/test_phase1_pipeline.py`
- **How it performed:** Tests confirmed clicks during `"speaking"` are rejected without setting the event, and stale events are cleared before wake-word waiting.

---

### T6. Sphere Input & Reduced Motion (Medium)
- **What was broken:** A cancelled pointer event (`pointercancel`) ran the click handler and could accidentally start listening. The sphere also had no keyboard activation or `prefers-reduced-motion` support.
- **What was fixed:**
  - Separated `onCancel` from `onUp` so `pointercancel` only cleans up listeners and drag state.
  - Added `tabIndex={0}`, `role="button"`, `aria-label`, focus outline (`:focus-visible`), and Enter/Space key activation.
  - Added a `prefers-reduced-motion: reduce` media-query listener that stops rotation and pulsing while still updating state colors and audio-level response.
- **Files changed:** `hud/src/components/UltronJarvisSphere.tsx`, `hud/src/styles.css`
- **Important finding on keyboard activation:** The HUD window is intentionally configured with `"focus": false` (`hud/src-tauri/tauri.conf.json`) and `WS_EX_NOACTIVATE` (`hud/src-tauri/src/lib.rs`) so it never steals focus from active apps. Because Windows refuses keyboard focus on that window, Tab/Enter/Space **cannot** activate the sphere during normal desktop use—it only works if focus is placed inside the WebView directly (e.g., during devtools testing). Click, drag, and Ctrl+scroll remain intact.

---

### T7. Separate "Play" and "Pause" Handling (Medium)
- **What was broken:** Both `"play"` and `"pause"` sent the blind `VK_MEDIA_PLAY_PAUSE` toggle key, so saying `"pause"` when music was already paused would actually **start** music. Furthermore, `fast_path.py` collapsed `"play"`, `"pause"`, and `"play pause"` into `"play_pause"`.
- **What was fixed (zero new dependencies):**
  - Used Windows 11's built-in WinRT media session manager (`GlobalSystemMediaTransportControlsSessionManager`) via a static, zero-input read-only PowerShell probe (~311 ms measured on this PC). No LLM or user input ever touches the command string.
  - Updated `fast_path.py` to route `"play"`/`"resume"` → `"play"`, `"pause"` → `"pause"`, and `"play pause"` / `"toggle playback"` / `"toggle media"` → `"play_pause"`. Added `"play"` and `"pause"` to `tool_registry.py`'s enum too.
  - Behavior:
    - `"pause"` while paused/stopped/closed → does nothing (`key_sent: false`).
    - `"pause"` while no active session exists → returns `unsupported` and does nothing (`key_sent: false`).
    - `"pause"` while playing → sends toggle key to pause (`key_sent: true`).
    - `"play"` while playing → does nothing (`key_sent: false`).
    - `"play"` while paused → sends toggle key to resume (`key_sent: true`).
    - `"play pause"` → still toggles unconditionally.
- **Files changed:** `backend/system_tools/media_focus.py`, `backend/router/fast_path.py`, `backend/brain/tool_registry.py`, `tests/test_phase2_router_and_tools.py`
- **Needs manual check:** Test `"pause"` while paused and `"play"` while playing with Spotify/YouTube/media player open on Windows. (Note: apps that don't register with Windows SMTC won't report a session, so `"pause"` safely refuses to guess.)

---

### T8. Cloud Request Timeouts (Medium)
- **What was broken:** Vertex AI and Google Cloud Text-to-Speech calls had no explicit timeout, so a stalled network call could hang a voice turn indefinitely.
- **What was fixed:**
  - Added a **20 s** timeout on Vertex AI (`types.HttpOptions(timeout=20000)` in milliseconds, matching `google-genai` docs).
  - Added a **15 s** timeout on Chirp 3: HD TTS (`streaming_synthesize`, `synthesize_speech`, and 5 s on `list_voices` warmup).
  - On TTS streaming timeout before any audio plays, skips the unary fallback (avoiding another 15 s wait) and raises `TimeoutError`.
  - `process_transcript` catches timeouts cleanly, unmutes the microphone, displays a clear `"Request Timed Out"` / `"Speech Timed Out"` HUD error toast, and returns state to `"idle"`.
- **Files changed:** `backend/brain/vertex_client.py`, `backend/audio/tts.py`, `backend/main.py`, `tests/test_phase1_pipeline.py`
- **How it performed:** Simulated timeouts for both Vertex AI and TTS recovered cleanly to `"idle"`, unmuted the mic, skipped fallback playback, and emitted the timeout HUD toast.

---

### T9. Local Server Limits (Medium)
- **What was broken:** Setting `HUD_WS_HOST=0.0.0.0` would expose unauthenticated transcripts on the local network, and `/recent?limit=-1` returned all stored rows in SQLite.
- **What was fixed:**
  - `load_settings()` now rejects any `HUD_WS_HOST` that is not a loopback address (`localhost`, `127.0.0.0/8`, or `::1`).
  - `/recent` now clamps `limit` strictly to **`1–50`**.
- **Files changed:** `backend/config.py`, `backend/daemon.py`, `tests/test_config.py`, `tests/test_phase3_daemon.py`
- **Note:** As specified, authentication is not part of this task—other local processes on the same machine can still read `/recent`.

---

### T10. Transcript Retention (Medium)
- **What was broken:** Raw voice transcripts and error messages stayed in SQLite forever.
- **What was fixed:**
  - Added `TRANSCRIPT_RETENTION_DAYS` (default **`30`**, validated `>= 1`) to `config.py` and `.env.example`.
  - Added `JarvisRepository.redact_old_interactions(retention_days)` and called it automatically at startup in `main()`.
  - Replaces `raw_transcript` (and non-null `error_message`) with `'[redacted]'` in older rows **without deleting rows**, so foreign-keyed `cost_ledger` totals remain completely intact.
- **Files changed:** `backend/config.py`, `.env.example`, `backend/db/repository.py`, `backend/main.py`, `tests/test_config.py`, `tests/test_db.py`
- **How it performed:** Test verified old rows were redacted, recent rows stayed untouched, monthly `cost_ledger` totals were unchanged, and running twice is idempotent.

---

### T11. Expanded HUD Panel Redesign (Medium)
- **What was broken:** The old drawer showed a used-space bar next to a free-space disk number, made healthy and urgent numbers look identical, duplicated size presets, and buried recent commands at the bottom.
- **What was fixed (no new dependencies, no web fonts, no message-shape changes):**
  - Moved the redesigned panel into `hud/src/components/HudDrawer.tsx` and updated `hud/src/App.tsx` and `hud/src/styles.css`.
  - Exact top-to-bottom order:
    1. Header: **"Jarvis"** + **"Settings"** toggle button
    2. Latest command: transcript (`15px`), tool name (if any), `"local"` or `"cloud"`, latency in ms, and status with icon + text
    3. Other recent commands on single truncated lines, or `"Say 'Hey Jarvis' or click the sphere"` when empty
    4. Alerts **only when true** (with icon + text + color): disk free `< 20 GB`, RAM `> 90%`, VRAM `> 90%`, battery `< 20%` unplugged, Vertex calls `>= 80%` of cap
    5. One compact row: CPU, RAM, VRAM, Battery (`"--"` if missing, `"AC"` if no battery)
    6. Collapsed Settings: Vertex calls today, monthly cost, Chirp characters left, **Reset position**
  - Removed the duplicate size presets from the drawer (kept compact `− / % / +` controls in the sphere bar and Ctrl+scroll on the sphere).
  - Kept the gold theme, used amber `#ff8800` for warnings and red `#ff5a4f` for failures (always paired with icon + text), local Windows fonts (`Segoe UI Variable` for text, `Cascadia Mono` for numbers), minimum `11px`, sentence case.
  - Kept `drawerRef` on the drawer root and added `recent` and `settingsOpen` to `syncInteractiveRegions` dependencies. Drawer scrolls (`overflow-y: auto`) without covering the sphere. Toasts, reconnect, and drag are unchanged.
- **Files changed:** `hud/src/components/HudDrawer.tsx` (new), `hud/src/App.tsx`, `hud/src/styles.css`
- **Needs manual check:** Visually inspect the expanded HUD at **70%**, **100%**, and **160%** scale on Windows.

---

### T12. Resize Drift (Low)
- **What was broken:** `set_hud_scale` anchored resizing at `70%` across the window width and `50%` vertically, while the sphere's actual center sits around **83.7%** across (and slightly above vertical center because of the meta bar underneath). That caused the sphere to jump sideways by over 100 px when resizing.
- **What was fixed:** Derived `sphere_center_offset(outer_w, outer_h, scale, dpi_scale)` directly from the CSS layout (`14px` right padding, `240px * scale` sphere width, `8px` meta-bar overhang) and used it to anchor resizing on both axes.
- **Files changed:** `hud/src-tauri/src/lib.rs`
- **How it performed:** Added Rust unit test `sphere_anchor_keeps_center_fixed_across_scales`, verifying exact center stability (`< 1e-6` error) across `0.5, 0.7, 1.0, 1.3, 1.6, 1.8` at 125% DPI. Live on-screen verification away from screen edges is recommended.

---

### T13. Multi-Monitor Brightness Stepping (Low)
- **What was broken:** `increase` / `decrease` read only the first monitor's brightness (`current_values[0]`) and applied that single target to every monitor, wiping out per-monitor differences.
- **What was fixed:** For multi-monitor `increase` / `decrease` (when `display` is not specified), Jarvis now reads each monitor's own current brightness, clamps each monitor independently to `0–100`, sets each by `display=idx`, and reports partial/total failures honestly per Zero Silent Fails.
- **Files changed:** `backend/system_tools/brightness.py`, `tests/test_phase2_router_and_tools.py`
- **How it performed:** Mocked two-monitor test (`[20, 95]` +10 → `[30, 100]`, then -30 → `[0, 65]`) passed.

---

### T14. Cached-Token Rate Mismatch (Low)
- **What was broken:** `.env.example` listed `VERTEX_CACHED_USD_PER_1M=0.075`, while `backend/config.py` and `backend/brain/vertex_client.py` defaulted to `0.03` for `gemini-3.5-flash-lite`.
- **What was fixed:** Checked Google Cloud Vertex AI pricing for **Gemini 3.5 Flash-Lite** (source: [Google Cloud Vertex AI Pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing)):
  - **Global endpoint:** `$0.30` / 1M standard input tokens, **`$0.03`** / 1M cached input tokens (90% cache read discount).
  - Non-global endpoint: `$0.33` standard input, `$0.033` cached input.
- Updated `.env.example` from `0.075` to **`0.03`**, so `config.py`, `vertex_client.py`, and `.env.example` all agree.
- **Files changed:** `.env.example`

---

### T15. Daily Vertex Cap Midnight Reset (Optional)
- **What was broken:** Daily Vertex AI calls were counted by UTC date, so in IST (+05:30) the cap reset at **5:30 am IST** instead of local midnight.
- **What was fixed:** Added `_local_day_bounds_utc()` so `get_daily_vertex_call_count()` and `get_telemetry_snapshot()` count by **local calendar day** while timestamps remain stored in UTC (keeping indexed range queries fast). Updated the circuit-breaker message from `"tomorrow UTC"` to `"tomorrow"`.
- **Files changed:** `backend/db/repository.py`, `backend/brain/circuit_breaker.py`, `tests/test_db.py`
- **How it performed:** Verified with an explicit IST (`+05:30`) midnight boundary test covering `23:59:59 IST` vs `00:00:00 IST` and `05:29:59 IST`.

---

### T16. Interrupting Replies While Speaking (Barge-In)
- **What was broken:** The microphone was completely muted during TTS playback, so you had to wait for Jarvis to finish speaking before saying another command.
- **What was fixed (single mic stream, zero new dependencies):**
  - Added **wake-only mode** on `SingleAudioStream` (`enable_wake_only()` / `disable_wake_only()`): frames go strictly to the wake-word monitor queue while the STT pre-roll ring buffer stays empty.
  - Added `BargeInMonitor` in `backend/audio/wake_word.py`, running **only** the wake-word engine (never Silero VAD or STT) on the same single mic stream while TTS plays.
  - Speaker self-trigger protection:
    - **300 ms startup blanking window** ignores initial chime/Bluetooth spikes.
    - **Elevated threshold while speaking** (`+0.20` above `WAKE_WORD_SENSITIVITY`, plus up to `+0.10` proportional to live outgoing TTS RMS, capped at `0.95`).
    - **2 consecutive hits required** for score-based engines (`openWakeWord`).
    - **250 ms post-stop tail drain** before resuming normal capture.
  - Added `cancel_event` cutoff in `ChirpTTS` (`streaming_synthesize` and `synthesize_speech`), slicing PCM into **50 ms chunks** so audio stops almost immediately when interrupted, calls `responses.cancel()`, skips unary fallback, and still logs the synthesis characters in `cost_ledger`.
  - When interrupted, `run_voice_loop` immediately captures the follow-up utterance (`play_chime=False`, `speech_start_timeout_s=2.5`) so the command right after `"Hey Jarvis"` isn't clipped.
  - Added `BARGE_IN_ENABLED=true` toggle in `backend/config.py` and `.env.example` so you can disable barge-in easily if loud speakers cause false triggers.
- **Files changed:** `backend/audio/stream.py`, `backend/audio/wake_word.py`, `backend/audio/tts.py`, `backend/config.py`, `.env.example`, `backend/main.py`, `tests/test_config.py`, `tests/test_phase1_pipeline.py`
- **How it performed:** Unit tests verified wake-only mode skips the ring buffer, blanking/threshold/consecutive-hit gating prevents premature triggers, TTS stops after 2 chunks on cancel while still logging cost, and the voice loop immediately listens for the interrupting command without a chime.
- **Needs manual check:** Test interrupting a long reply with `"Hey Jarvis"` over headphones first, then over speakers (if speakers ever self-trigger, raise `WAKE_WORD_SENSITIVITY` or set `BARGE_IN_ENABLED=false`).

---

### T17. README, CI & Test Portability (Feature)
- **What was broken:** No `README.md`, no CI workflow, and audio modules imported `sounddevice` at module load time (preventing tests from importing without PortAudio).
- **What was fixed:**
  - Moved `import sounddevice as sd` inside the functions that actually open audio hardware (`stream.py`, `tts.py`, `wake_word.py`).
  - Guarded `test_performance_tool_live_smoke` with a Windows platform skip check so non-Windows test runs don't fail on Windows drive paths.
  - Added [README.md](file:///e:/jarvis/README.md) covering architecture, setup, Google Cloud ADC auth, `.env` settings, CLI/daemon/HUD commands, safety guardrails, and running tests.
  - Added [.github/workflows/ci.yml](file:///e:/jarvis/.github/workflows/ci.yml) running `pytest` and HUD `npm run build` on `windows-latest`.
- **Files changed:** `backend/audio/stream.py`, `backend/audio/tts.py`, `backend/audio/wake_word.py`, `tests/test_phase1_pipeline.py`, `tests/test_phase2_router_and_tools.py`, `README.md` (new), `.github/workflows/ci.yml` (new)
- **How it performed:** Verified in a clean Python subprocess with `sys.modules["sounddevice"] = None` that `backend.audio.stream`, `backend.audio.tts`, and `backend.audio.wake_word` all import cleanly.

---

## Final Manual Windows Checklist

Run these live checks on your PC before tagging/shipping:
- [ ] Wake, command, spoken reply
- [ ] Follow-up question that refers to the previous answer (within 2 min)
- [ ] Say `"close VS Code"`, then say something unrelated, then `"okay"` or `"confirm"` — VS Code stays open
- [ ] Disconnect the network mid-request — timeout/error toast shown, then listening resumes
- [ ] Play/pause with a media app open (especially `"pause"` while already paused)
- [ ] Open the expanded HUD at **70%**, **100%**, and **160%** scale — check layout and that it never covers the sphere
- [ ] Drag and resize the HUD away from screen edges — sphere stays anchored in place
- [ ] Interrupt a long spoken reply by saying `"Hey Jarvis"` — playback cuts off immediately and Jarvis captures the next command (test headphones first, then speakers; toggle `BARGE_IN_ENABLED=false` if needed)
- [ ] Test multi-monitor brightness increase/decrease if two controllable monitors are attached
