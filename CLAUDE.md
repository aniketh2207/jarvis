# Jarvis

Windows 11 voice agent: Python backend (wake word, STT, router, Vertex AI,
Cloud TTS) plus a Tauri + React HUD in hud/.

## Always
- Read rules.md before any change. Ask me before editing backend/router/
  or backend/system_tools/, and before adding dependencies.
- Work on one task from docs/JARVIS_PHASE2_PLAN.md at a time.
- Show a plan first and wait for my OK before editing.
- Run `python -m pytest -q` (and `npm run build` in hud/ for HUD changes)
  before saying a task is done.
- No real Google Cloud calls in tests. Never read or print .env.
- Destructive tool actions must go through the confirmation gate.
- Say what you could not verify (Windows-only behavior, mic, speakers).
- Update the task's Result line when finished.

## Commands
- Backend tests: python -m pytest -q
- HUD build: cd hud && npm run build
