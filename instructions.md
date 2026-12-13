# Jarvis v1 — Phased Build Runbook

Follow these phases strictly in order. Do not begin a new phase until the current phase's **Exit Criteria** are verified by the human developer.

---

## Phase 0: Pre-Flight & Repo Scaffold (Voice Foundation)
**Goal:** Establish the clean repo structure, SQLite database, and verify local GPU/mic hardware before writing app logic.

### Tasks
1. Initialize the project directory structure:
   ```text
   jarvis/
   ├── rules.md
   ├── Instructions.md
   ├── .env.example
   ├── requirements.txt
   ├── backend/
   │   ├── config.py           # Env vars, STT_DEVICE (cuda|cpu), USD_TO_INR, daily cap
   │   ├── db/
   │   │   ├── schema.py       # SQLite: interactions, cost_ledger, workspaces
   │   │   └── repository.py   # CRUD + monthly INR & Chirp free-tier rollup queries
   │   ├── audio/
   │   │   ├── stream.py       # Single 16 kHz mono PCM ring buffer
   │   │   ├── wake_word.py    # Porcupine ("Jarvis") or openWakeWord listener
   │   │   ├── stt.py          # Faster-Whisper (int8, cuda/cpu toggle, VAD cutoff)
   │   │   └── tts.py          # Google Cloud Chirp 3: HD synthesis + local playback
   │   ├── brain/
   │   │   ├── vertex_client.py # Vertex AI Gemini 4 Hydrogen (thinking_level=minimal)
   │   │   └── circuit_breaker.py
   │   ├── router/             # [HUMAN REVIEW REQUIRED] Fast-Path normalizer & matcher
   │   ├── system_tools/       # [HUMAN REVIEW REQUIRED] 6 Win32/psutil tools
   │   └── main.py             # CLI test runner (Phase 1) -> WebSocket daemon (Phase 3)
   ├── scripts/
   │   └── preflight_probe.py  # Standalone hardware + GCP auth verification script
   └── tests/
   ```
2. Implement `backend/db/schema.py` with three SQLite tables:
   - `interactions(id, timestamp, raw_transcript, route, tool_name, status, error_message, latency_ms)`
   - `cost_ledger(id, timestamp, service, model_or_voice, input_tokens, output_tokens, thought_tokens, tts_chars, cost_inr)`
   - `workspaces(alias, path, open_in_background)`
3. Build `scripts/preflight_probe.py` to test:
   - GTX 1650 CUDA/cuDNN availability and `faster-whisper` (`small.en`, `int8`) inference time (<500 ms target) + CPU fallback check.
   - Single-stream 16 kHz microphone capture.
   - GCP Application Default Credentials (ADC) authentication for Vertex AI and Google Cloud Text-to-Speech.

### Phase 0 Exit Criteria
- `preflight_probe.py` passes all 3 checks on the developer's Windows machine.
- SQLite DB initializes cleanly with zero errors.
- **PAUSE for human sign-off.**

---

## Phase 1: End-to-End Voice Pipeline & CLI System Test (CURRENT PRIORITY)
**Goal:** Connect Wake Word → STT → Vertex AI → Chirp 3: HD TTS and test live from the Windows terminal—no frontend, no OS tools yet.

### Tasks
1. **Audio Loop (`backend/audio/`):**
   - Implement `stream.py` with a single 16 kHz mono PCM input stream and ring buffer.
   - Wire `wake_word.py` to listen offline for `"Jarvis"`. On trigger, play a short local chime and hand the buffer to VAD + `stt.py` (`faster-whisper`).
   - Stop recording cleanly on silence timeout (e.g., 1.2s–1.5s) and return the transcript.
2. **Vertex AI Connection (`backend/brain/vertex_client.py`):**
   - Connect to Vertex AI **Gemini 4 Hydrogen** with `thinking_level=minimal`.
   - Enforce the daily circuit breaker (`circuit_breaker.py`).
   - Extract exact `usage_metadata` tokens on every response and write INR cost to `cost_ledger`.
3. **Voice Output (`backend/audio/tts.py`):**
   - Synthesize replies via **Google Cloud Chirp 3: HD** (British male voice profile) and stream/play audio immediately through Windows default audio output.
   - Log exact character count to `cost_ledger` and print remaining monthly free-tier characters (`1,000,000 - used`).
4. **CLI Test Harness (`backend/main.py`):**
   - Run an interactive terminal loop that prints: `[WAKE] -> [TRANSCRIPT] -> [ROUTE] -> [RESPONSE] -> [LATENCY ms] -> [COST ₹]`.
   - Include a `--cost-report` CLI flag that prints total commands, INR spent this month, and Chirp 3: HD characters used.

### Phase 1 Exit Criteria
- Developer says `"Jarvis, run a voice systems check"` from the terminal.
- Jarvis wakes up, transcribes accurately, responds via Chirp 3: HD in <2.0s, and logs both the interaction and exact INR/character cost to SQLite.
- Zero mic lockups across 10 consecutive wake-word triggers.
- **PAUSE for human sign-off before Phase 2.**

---

## Phase 2: Local Fast-Path Router & 6 Windows System Tools
**Goal:** Add deterministic local routing and the 6 Windows system-level controls with strict JSON status contracts.

### Tasks (Coordinate closely with Human Developer)
1. **Text Normalizer & Fast-Path Router (`backend/router/`):**
   - Normalize STT output (lowercase, strip punctuation/filler words like `"points"`/`"percent"`, convert number words `"forty"` → `40`).
   - Match single-intent commands deterministically (₹0, <50 ms). Route compound sentences (`and`, `then`) or unrecognized utterances to Vertex AI.
2. **6 System Tools (`backend/system_tools/`):**
   - `volume.py` (`pycaw`): mute, unmute, set, increase/decrease.
   - `brightness.py` (`screen-brightness-control`): WMI + DDC/CI with explicit `"unsupported"` return if monitor blocks DDC/CI.
   - `media_focus.py`: Win32 virtual media keys (play/pause/next/prev), lock screen (confirmation-gated), Focus Assist toggle with explicit `"unsupported"` fallback if Windows 11 restricts it.
   - `workspace.py`: SQLite `workspaces` lookup + Win32 `SW_SHOWNOACTIVATE` background folder launch.
   - `apps.py`: Allowlisted app open (non-focus-stealing) + graceful `WM_CLOSE` (confirmation-gated for IDEs/browsers).
   - `performance.py`: `psutil` CPU, RAM, disk, battery, and top resource-consuming processes.
3. **Vertex AI Tool Registration:**
   - Expose the 6 tools as strict JSON schemas to Gemini 4 Hydrogen.
   - Enforce `requires_confirmation: true` in Python for destructive actions.
   - Write pytest unit tests for normalizer edge cases, compound-command fallthrough, and error/unsupported responses.

### Phase 2 Exit Criteria
- All 6 tool categories execute reliably from voice in the CLI.
- Opening a workspace while typing in Cursor does **not** steal keyboard focus.
- Triggering an unsupported or invalid command speaks the exact error (zero silent fails).
- **PAUSE for human sign-off before Phase 3.**

---

## Phase 3: Floating Jarvis HUD (Tauri + React/TypeScript)
**Goal:** Wrap the verified daemon in the Option 1 minimized floating orb + 3-second toast UI.

### Tasks
1. Expose the Python daemon over a local WebSocket (`ws://127.0.0.1:<port>`) emitting state events (`idle`, `listening`, `thinking`, `speaking`, `error`, `toast`).
2. Scaffold a Tauri + React/TypeScript transparent, frameless, always-on-top window:
   - Animated Jarvis orb reflecting the 5 live states.
   - Click-through on transparent pixels (`WS_EX_TRANSPARENT`), interactive on the orb itself.
   - 3-second non-focus-stealing toast displaying executed action or explicit failure reason.
3. **Phase 0 Validation Gate:** Run daily for 7 consecutive days (target: ≥95% reliability, ≥10 commands/day) before planning v1.1 (expanded telemetry & live cost dashboard).