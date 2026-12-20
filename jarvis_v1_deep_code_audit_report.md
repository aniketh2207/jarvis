# J.A.R.V.I.S. v1 — Deep Codebase Audit Report

**Repository:** `aniketh2207/jarvis` (Phases 0–3 Complete)  
**Target Environment:** Windows 11 Desktop · 24 GB RAM · NVIDIA GeForce GTX 1650 (4 GB VRAM)  
**Audit Date:** December 18, 2026  

---

## Executive Summary

The v1 codebase closely adheres to `rules.md` and `instructions.md`. The core architectural pillars—single-stream 16 kHz audio capture, strict JSON tool contracts, Python-enforced `ConfirmationGate`, SQLite WAL mode with `cost_ledger`, and the frameless `WS_EX_NOACTIVATE` Tauri HUD—are cleanly structured and well-tested across Phases 1–2.

However, a line-by-line audit identified **9 functional/security bugs**, **3 runtime performance drains**, and **5 accuracy/hardening adjustments** that should be resolved before daily use.

---

## 1. Critical & High-Priority Bugs

### 1.1 CORS Blocks `/recent` in the Tauri HUD
* **Severity:** Critical
* **Files:** `backend/daemon.py`, `hud/src/App.tsx`
* **Issue:** `App.tsx` fetches `http://127.0.0.1:8765/recent?limit=3` from the Tauri WebView origin (`http://tauri.localhost` or `http://127.0.0.1:1420`), but FastAPI does not configure `CORSMiddleware`. Every request fails silently into the `catch {}` block, leaving the HUD's recent-interactions drawer permanently empty.
* **Fix:** Push recent interactions over the existing `/ws` WebSocket (on connect and after each toast) to eliminate HTTP polling and CORS entirely, or add `CORSMiddleware` restricted strictly to local Tauri/Vite origins.

### 1.2 64-Bit Windows `HWND` Truncation & Broken `get_last_error()`
* **Severity:** Critical
* **Files:** `backend/system_tools/apps.py`, `backend/system_tools/workspace.py`
* **Issue:**
  * `user32.SendMessageTimeoutW`, `GetWindowThreadProcessId`, `GetForegroundWindow`, and `SetForegroundWindow` are invoked without explicit `.argtypes` and `.restype`. On 64-bit Windows, `ctypes` defaults to 32-bit `c_int`, which truncates 64-bit `HWND` pointers and risks `OverflowError`.
  * `workspace.py` calls `ctypes.get_last_error()` after `ctypes.windll.kernel32.CreateProcessW(...)`, but `ctypes.windll` does not set `use_last_error=True`. Failed launches will erroneously report `Win32 error 0`.
* **Fix:** Instantiate `ctypes.WinDLL("kernel32", use_last_error=True)` and `ctypes.WinDLL("user32", use_last_error=True)`, and declare `.argtypes` / `.restype` using `ctypes.wintypes.HWND` (`c_void_p`) for every Win32 API call.

### 1.3 Closing `"explorer"` Can Target the Windows Shell / Taskbar
* **Severity:** Critical
* **File:** `backend/system_tools/apps.py`
* **Issue:** `"explorer"` is allowlisted with `destructive_close=False`. `_send_wm_close_to_pids` sends `WM_CLOSE` to *all* visible top-level windows owned by `explorer.exe`, which can hit non-folder shell windows or trigger the Windows shutdown dialog.
* **Fix:** When closing `explorer.exe`, filter `EnumWindows` using `GetClassNameW` to target only `CabinetWClass` (File Explorer folder windows), or mark `explorer` as `destructive_close=True`.

### 1.4 Zero-Silent-Fails Loophole on Compound Commands
* **Severity:** Critical
* **File:** `backend/brain/vertex_client.py`
* **Issue:** Inside `generate_reply()`, `last_tool_status` is overwritten on each tool execution. If Tool #1 (`control_brightness`) returns `"unsupported"` and Tool #2 (`control_volume`) returns `"ok"`, `final_status` resolves to `"ok"`—turning the HUD green and logging `"ok"` in SQLite despite the failure.
* **Fix:** Aggregate tool statuses by worst-case severity (`error` > `unsupported` > `needs_confirmation` > `ok`) and concatenate all non-`ok` error messages across the turn.

### 1.5 Silent Voice Worker Thread Crashes in `--daemon` Mode
* **Severity:** High
* **File:** `backend/main.py`
* **Issue:** `run_voice_loop` executes in a `daemon=True` background thread. If CUDA OOMs, a DLL fails, or the microphone driver errors out, the thread terminates silently while `uvicorn` continues returning `/health -> {"status": "ok", "state": "idle"}`.
* **Fix:** Wrap `run_voice_loop` in a top-level `try/except` that emits `hud.emit_state("error", ...)` and an error toast, and expose `voice_loop_alive: bool` on `/health`.

### 1.6 Dismissal Filter Can Bypass Armed `ConfirmationGate`
* **Severity:** High
* **File:** `backend/main.py`
* **Issue:** If a destructive confirmation is armed (30s TTL) and the 5s follow-up window expires, saying *"Hey Jarvis, cancel"* on a fresh wake hits `is_dismissal_or_noise()` *before* checking `confirmation_gate.get_active()`. Jarvis replies *"Standing by"* without clearing the armed gate.
* **Fix:** Check `fast_path.confirmation_gate.get_active()` before `is_dismissal_or_noise()` in the initial wake branch of `run_voice_loop()`, matching the follow-up branch.

### 1.7 Wake Chime Bleeds Into Microphone Capture
* **Severity:** High
* **File:** `backend/audio/wake_word.py`
* **Issue:** `capture_utterance()` triggers `play_wake_chime(blocking=False)` (160 ms) and immediately reads from the unmuted microphone stream. On laptop or desk speakers, the chime leaks into `pre_speech_chunks` and can false-trigger VAD or Whisper hallucinations.
* **Fix:** Mute `mic_stream` during the 160 ms chime (`mute_input()` → `play_wake_chime(blocking=True)` → `unmute_input()`), or enforce a 180 ms mute guard before VAD capture starts.

### 1.8 `"in the background"` Breaks Fast-Path Regex Matching
* **Severity:** Medium
* **File:** `backend/router/fast_path.py`
* **Issue:** Utterances like *"Open Jarvis workspace in the background"* or *"Open notepad in the background"* fail `re.fullmatch`, unnecessarily falling through to Vertex AI.
* **Fix:** Append optional `(?:\s+in\s+(?:the\s+)?background)?` to the workspace and app `open` regex patterns.

### 1.9 4-Round Tool Loop Can Exit Without a Spoken Reply
* **Severity:** Medium
* **File:** `backend/brain/vertex_client.py`
* **Issue:** If Gemini emits function calls on round 4 (`range(4)`), the loop exits without a final text-generation pass, causing `reply_text` to fall back to a generic placeholder even though the tools succeeded.
* **Fix:** If function calls execute on the final round, perform one final tool-free `generate_content` call (or synthesize a direct summary from the tool response messages).

---

## 2. Performance & Resource Optimizations

### 2.1 Unthrottled 60 FPS 3D Canvas Drain While Idle
* **File:** `hud/src/components/UltronJarvisSphere.tsx`
* **Issue:** Even in `idle` standby, the HUD runs an unthrottled 60 FPS `requestAnimationFrame` loop on a `460×460` logical (`920×920` physical at 2× DPR) canvas using additive blending (`lighter`), 368 Fibonacci nodes, ~600 double-stroked Bezier curves, 444 `drawImage` calls, and 6 new `Path2D()` allocations per frame. This continuously consumes CPU/GPU on the GTX 1650 while coding.
* **Fix:**
  * Frame-skip `render(now)` to **15–20 FPS** while `curState === "idle"`, switching to 60 FPS only during `listening`, `thinking`, `speaking`, and `error`.
  * Reduce default `BASE_SPHERE_SIZE` from `460px` to `200–240px`.

### 2.2 Unused Real-Time Callback Allocations in Audio Stream
* **File:** `backend/audio/stream.py`
* **Issue:** `_callback()` converts every 512-sample frame via `pcm.tolist()` and extends a 12,800-element Python `deque` under a lock every 32 ms, even though `snapshot_ring()` is never called in production (only in tests).
* **Fix:** Remove the Python-int `deque` from the PortAudio callback, or replace it with a fixed pre-allocated NumPy circular buffer only if pre-roll audio is actively fed into STT.

### 2.3 SQLite Connection Churn & Unindexed Date Queries
* **Files:** `backend/daemon.py`, `backend/db/repository.py`
* **Issue:** `_telemetry_loop()` polls every 2.5s and opens two separate SQLite connections (each running 4 `PRAGMA` statements, ~2,880 connections/hour). Additionally, `substr(timestamp, 1, 10) = ?` prevents SQLite from using `idx_cost_ledger_timestamp`.
* **Fix:** Replace `substr(...)` filters with indexed range queries (`timestamp >= ? AND timestamp < ?`) and combine telemetry queries into a single repository method/connection.

---

## 3. Architecture, Security & Cost Accuracy Adjustments

* **WebSocket Origin & CSP Hardening (`backend/daemon.py`, `hud/src-tauri/tauri.conf.json`):**
  * `/ws` currently accepts connections from any origin, allowing any browser tab to trigger `{"type": "trigger_listen"}` on `ws://127.0.0.1:8765/ws`. Validate the `Origin` header against local Tauri/Vite origins (or require a per-boot shared token).
  * Replace `"csp": null` in `tauri.conf.json` with a strict local CSP (`default-src 'self'; connect-src 'self' ws://127.0.0.1:8765 http://127.0.0.1:8765; style-src 'self' 'unsafe-inline'`).
* **Model Rate-Card & FX Drift (`backend/config.py`, `backend/audio/tts.py`, `backend/brain/vertex_client.py`):**
  * Default `USD_TO_INR` is hardcoded to `86.50` across multiple files (outdated vs. ~₹92).
  * Switching `VERTEX_MODEL` in `.env` without manually updating token rate env vars silently under-reports INR spend. Add a built-in model rate-card dictionary in `config.py` with env vars as explicit overrides.
  * In `tts.py`, if `streaming_synthesize` fails mid-stream and falls back to `_play_unary_fallback`, audio plays twice and both requests may be billed while `cost_ledger` logs once. Only fall back if `first_audio_ms is None`, and log both attempts if a fallback occurs.
  * Initialize `logging.basicConfig` in `main.py` so warnings (such as `ThinkingLevel.MINIMAL` → `LOW` fallback) are visible in the terminal.
* **Dynamic Workspace Aliases for Vertex AI (`backend/brain/tool_registry.py`):**
  * Inject `repository.list_workspaces()` aliases into the `open_workspace` schema or system prompt so Gemini does not have to guess registered aliases during compound commands.
* **Windows 11 System-Tool Edge Cases (`workspace.py`, `apps.py`, `volume.py`):**
  * Drop `CREATE_NEW_CONSOLE` in `launch_win32_no_focus` for GUI apps and verify focus-preservation timing for `explorer.exe` and Electron apps (which often take >250 ms to create windows).
  * Note that Windows 11 UWP Calculator's top-level window is hosted by `ApplicationFrameHost.exe`, so closing `CalculatorApp.exe` via `EnumWindows` PID matching will not find the window.
  * In `volume.py`, handle `RPC_E_CHANGED_MODE` (`-2147417850`) inside `_com_scope()` so `CoInitialize()` never fails if the thread already initialized COM in MTA mode.
* **Git Hygiene (`.gitignore`):**
  * Add `hud/src-tauri/gen/` to `.gitignore` and untrack the ~314 KB of auto-generated Tauri schema files (`git rm -r --cached hud/src-tauri/gen`).

---

## 4. Recommended v1.1 Upgrades

1. **Microphone Disconnect Watchdog (`stream.py` / `main.py`):** Detect >5s of consecutive `None` frames (e.g., Bluetooth headset sleep/disconnect), re-open `SingleAudioStream` on the active Windows default input, and emit a HUD toast.
2. **Global Push-to-Talk Hotkey (`hud/src-tauri/src/lib.rs`):** Bind a shortcut (e.g., `Ctrl+Shift+Space`) via `tauri-plugin-global-shortcut` to send `trigger_listen` over WebSocket for noisy environments.
3. **Interactive Confirmation Buttons on HUD Toast (`hud/src/App.tsx`):** Render `[CONFIRM]` / `[CANCEL]` buttons directly on `needs_confirmation` toasts to resolve `ConfirmationGate` with one click.
4. **Windows System Tray Icon (`hud/src-tauri/src/lib.rs`):** Add a tray menu (*Show/Hide HUD*, *Toggle CPU/GPU STT*, *Quit*) since `skipTaskbar: true` is enabled.

---

## 5. Actionable Remediation Checklist

### Batch 1 — Stability & Security (~30 mins)
- [ ] Fix 64-bit Win32 `argtypes`/`restype` and `use_last_error=True` in `apps.py` and `workspace.py`.
- [ ] Restrict `explorer.exe` `WM_CLOSE` to `CabinetWClass` windows in `apps.py`.
- [ ] Aggregate worst-case tool status and handle final-round tool calls in `vertex_client.py`.
- [ ] Check `confirmation_gate.get_active()` before `is_dismissal_or_noise()` in `main.py`.
- [ ] Catch fatal exceptions in `run_voice_loop` daemon thread and expose `voice_loop_alive` on `/health`.
- [ ] Validate WebSocket `Origin` in `daemon.py`, lock CSP in `tauri.conf.json`, and push `recent` over `/ws` (fixes CORS).

### Batch 2 — Audio & Performance (~30 mins)
- [ ] Throttle `UltronJarvisSphere.tsx` to 15–20 FPS in `idle` and reduce default orb size.
- [ ] Mute `mic_stream` during the 160 ms wake chime in `wake_word.py`.
- [ ] Remove unused `_ring` `tolist()` overhead from `stream.py`.
- [ ] Add optional `in (the) background` suffix matching in `fast_path.py`.
- [ ] Switch `repository.py` date queries to indexed range comparisons and consolidate telemetry DB reads.

### Batch 3 — Cost Accuracy & Repo Hygiene (~15 mins)
- [ ] Add model rate-card lookup and updated `USD_TO_INR` default in `config.py`.
- [ ] Guard `tts.py` unary fallback so it only triggers before first audio byte and logs accurately.
- [ ] Inject registered SQLite workspace aliases into Vertex AI tool context.
- [ ] Add `hud/src-tauri/gen/` to `.gitignore` and remove cached schema files from Git.