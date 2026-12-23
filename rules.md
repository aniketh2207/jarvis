# Jarvis v1 — Engineering Rules & Agent Boundaries (Antigravity Hydrogen High)

## 1. Ownership Split (80/20 Rule)
- **Hydrogen High (80% — Implementation & Scaffolding):**
  - Repository structure, dependency management, FastAPI/WebSocket daemon, SQLite schema and repositories, Vertex AI & Google Cloud TTS wrappers, logging, cost telemetry, and unit/integration tests.
  - Frontend (Tauri + React/TypeScript floating orb HUD) — **strictly deferred until Phase 3**.
- **Human Developer (20% — System Architecture & Security Gatekeeper):**
  - Owns, reviews, or co-writes all OS-level Win32 hooks, the Local Fast-Path intent router/normalizer, allowlisted app/workspace configs, and hardware/driver verification (CUDA, microphone stream, DDC/CI).
- **Mandatory Pause Rule:** Hydrogen MUST stop and request explicit human approval before:
  1. Moving from one phase to the next.
  2. Modifying any file under `backend/system_tools/` or `backend/router/`.
  3. Installing any new system-level dependency or changing GCP model/billing configurations.

## 2. Target Environment & Hardware Constraints
- **OS:** Windows 11 desktop.
- **Hardware:** 24 GB RAM, NVIDIA GeForce GTX 1650 (4 GB VRAM).
- **VRAM Guardrail:** Local STT (`faster-whisper`, `int8`) must stay under ~1.2 GB VRAM and MUST support a single environment/config flag (`STT_DEVICE=cpu|cuda`) to offload to CPU instantly when the GPU is needed for PyTorch or gaming.
- **No Heavy Infrastructure for v1:** Use local Python + embedded SQLite (`sqlite3` / SQLAlchemy). Do not introduce Docker, PostgreSQL, or Redis for v1.

## 3. Non-Negotiable Architecture Rules
- **Voice-First Execution Order:** Do NOT scaffold, create, or install Tauri, React, or any frontend files until the end-to-end voice pipeline (Wake Word → STT → Brain → TTS playback) is tested and verified from the Windows terminal.
- **Single-Stream Audio Capture:** Never open two separate microphone streams for Wake Word and STT. Use one shared 16 kHz mono PCM audio stream feeding a ring buffer, transitioning cleanly from wake-word detection to VAD-gated STT capture.
- **Two-Tier Hybrid Brain:**
  - **Local Fast Path (₹0, <50 ms):** Deterministic Python normalizer + strict full-utterance matcher for predefined system commands (volume, brightness, media, workspace opener, app open/close, system status). Never fire the Fast Path on compound commands (e.g., containing `"and"` / `"then"`) or partial matches—route those to Vertex AI.
  - **Smart Path (Vertex AI):** Use **Gemini 4 Hydrogen** (or `Gemini 3.5 Flash-Lite`) via Vertex AI ADC. **`thinking_level` MUST be set to `minimal`** on every call to prevent 5–10× output token inflation.
- **TTS Engine:** Google Cloud Text-to-Speech **Chirp 3: HD** (using the same GCP project and ADC credentials as Vertex AI).

## 4. Zero Silent Fails Contract
Every local system tool MUST return this exact JSON envelope—no bare strings, no swallowed exceptions, and no `None` returns:

```json
{
  "status": "ok | error | unsupported | needs_confirmation",
  "action": "string_tool_name",
  "message": "Clear, human-readable explanation of what happened or why it failed",
  "data": {}
}
```

- **No Hallucinated Success:** System instructions for Vertex AI must strictly forbid claiming an action succeeded unless the tool returned `"status": "ok"`.
- **Mandatory Feedback:** Any `"error"` or `"unsupported"` status (e.g., external monitor blocking DDC/CI brightness) MUST be spoken aloud via TTS and logged in SQLite.

## 5. Security & Safety Guardrails
- **No Arbitrary Shell Execution:** Passing LLM-generated strings to `subprocess`, `os.system`, `cmd.exe`, or PowerShell is strictly BANNED.
- **Allowlist Only:** Apps and workspaces may only be opened/closed via explicit aliases mapped in SQLite (`workspaces`) or a reviewed config allowlist.
- **Non-Focus-Stealing Execution:** Background folder/app launches must use Win32 `SW_SHOWNOACTIVATE` / `SW_SHOWMINNOACTIVE` (never `os.startfile()`).
- **Graceful Closing:** Never default to `taskkill /F`. Send `WM_CLOSE` first.
- **Confirmation Boundary:**
  - Fast-Path commands (volume, brightness, media) execute immediately with zero clarification.
  - Ambiguous AI-routed commands may trigger a clarification question from Vertex AI.
  - Destructive actions (closing browsers, Terminal or Notepad, locking the PC, force-closing apps) MUST enforce a hardcoded Python `requires_confirmation: true` gate that the LLM cannot override. Closing VS Code or Cursor does not ask, because they auto-save. Risk levels live only in `backend/system_tools/risk.py`.

## 6. Local Storage, Privacy & Cost Table (`cost_ledger`)
- **Database Engine & Path:** Embedded SQLite stored at `./data/jarvis.db` (configurable via `DB_PATH` in `.env`). Add `data/*.db`, `data/*.db-wal`, and `data/*.db-shm` to `.gitignore` so personal paths, transcripts, and usage logs never commit to Git.
- **Concurrency Mode:** Enable **WAL mode** (`PRAGMA journal_mode=WAL;`) and a `busy_timeout` (`PRAGMA busy_timeout=5000;`) on every connection so background voice writes and CLI/HUD reads never raise `database is locked` errors.
- **No Raw Audio on Disk:** Store **text transcripts only** in SQLite. Discard raw microphone PCM buffers from RAM immediately after Faster-Whisper finishes transcribing, and never cache or write Chirp 3: HD audio clips to disk (per Google Cloud TTS terms).
- **Required Tables:**
  1. `interactions`: `id`, `timestamp`, `raw_transcript`, `route` (`local_fast_path` | `vertex_ai`), `tool_name`, `status` (`ok` | `error` | `unsupported` | `needs_confirmation`), `error_message`, `latency_ms`.
  2. `workspaces`: `alias` (PK), `path`, `open_in_background`.
  3. **`cost_ledger` (Mandatory Cost Tracking Table):** Every paid or metered cloud call MUST insert a row linked to its `interaction_id` with:
     - `id`, `timestamp`, `interaction_id` (FK → `interactions.id`)
     - `service` (`vertex_ai` | `cloud_tts`), `model_or_voice`
     - `input_tokens`, `output_tokens`, `thought_tokens`, `cached_tokens` (parsed directly from Vertex AI `usage_metadata`)
     - `tts_chars` (exact character count sent to Chirp 3: HD `text:synthesize`)
     - `cost_usd`, `cost_inr`, `fx_rate_inr`
- **Cost & Quota Rules:**
  - **Serverless Only:** Never deploy custom GPU endpoints on Vertex AI.
  - **Chirp 3: HD Free-Tier Accounting:** Track cumulative monthly `tts_chars` against the 1,000,000 free characters/month tier (`cost_inr = 0.0` while within the free tier; calculate overage cost if exceeded).
  - **Circuit Breaker:** Enforce a configurable local daily Vertex AI request cap (default: `100` calls/day) before making API calls to prevent runaway test loops from draining GCP credits.