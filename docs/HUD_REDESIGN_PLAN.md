# HUD redesign: two modes

Written on 2026-12-24. Tasks without a Result line are not built yet.

**Goal:** an Iron Man look with two modes that share one core and one set of colors.
- **HUD mode:** the small floating core, on top of the desktop, as today.
- **Full-screen mode:** a command center with the same core in the middle and panels around it.

**Look:** open [hud_sketch.html](hud_sketch.html) in a browser. It shows both modes and all five states. Its values are samples. It is a guide for the look, not code to copy as it is.

## Rules for every task
1. Read `rules.md` first. One task per session, on its own branch, and show a short plan before editing.
2. No new packages. The core is drawn on a canvas and the panels are plain CSS.
3. Do not edit `backend/router/` or `backend/system_tools/`. No task below needs it.
4. Show only real data. No made-up readings, fake code text or decorative numbers.
5. Text is at least 11 px at 100% size.
6. The red "Screen > cloud" and "Clipboard > cloud" warning must be visible whenever it applies, in both modes.
7. Before saying a task is done: `python -m pytest -q`, `npm run build` in `hud/`, `cargo test` in `hud/src-tauri/` if Rust changed, and rebuild the desktop program. Then fill in the Result line and say what was not checked on the real desktop.

## Order

| ID | Task | You get | Risk |
|----|------|---------|------|
| H1 | New core | The new look on the floating HUD | Low |
| H2 | Panel and reply box, no status bar | Clear edges, titles and readable text | Low |
| H3 | Full-screen window | Switching between the two modes | High |
| H4 | Full-screen panels | System, timers, notes, activity, AI usage | Medium |

Do them in this order. Each one can be used on its own before the next starts.

---

## H1. New core
> Replace the gold sphere with the layered cyan and orange core from the sketch, on the floating HUD only.

**Files:** new `hud/src/components/JarvisCore.tsx`, `hud/src/App.tsx`, `hud/src/styles.css`. Delete `UltronJarvisSphere.tsx` once nothing uses it.

- **Rings:** cyan on the left fading to orange on the right, a dashed ring, fine ticks, a glowing inner ring, a bright center, and a few lines reaching outward.
- **Gauges:** the three bright flares mark CPU, RAM and VRAM from the telemetry already sent to the HUD. A missing value (VRAM can be empty) draws a dim arc with no flare.
- **States:** colors, speed and brightness blend from one state to the next.

| State | Core |
|-------|------|
| Standby | Slow, cyan and orange |
| Listening | Fully cyan, inner ring follows the mic level |
| Thinking | Rings turn faster |
| Speaking | Inner ring ripples with the voice level |
| Error | Red rings |
| Offline | Dim, almost still |

- **Backing:** a soft dark disc behind the core, so it can be seen on bright wallpaper.
- **Small sizes:** below 80%, drop the fine ticks and the outward lines.
- **Keep:** click to talk, drag to move, Ctrl+scroll to resize, keyboard use, the reduced-motion setting, and the slower drawing on standby (about 18 frames a second).
- **Keep the 240 px base size.** It is set in both `App.tsx` and `lib.rs`, and the two must match.

**Done when:** all states look right at 50%, 100% and 180% on dark and bright wallpaper, and standby uses no more CPU or GPU than the old sphere (measure both before deleting it).

**Result:** Built on 2026-12-24 on branch `feat/hud-core` (`hud/src/components/JarvisCore.tsx`); the old sphere is deleted. All five states and offline were checked at 240 px on dark and bright backgrounds and at 120 and 192 px on dark; standby and speaking also at 432 px. Standby, speaking and error were checked with reduced motion. A click and Enter start listening, a drag does not, and Ctrl+scroll resizes. While busy it draws about 30 frames a second instead of 60. CPU use of the desktop program with sample data, old to new, as a share of one core: standby 20% to 17%, thinking 95% to 25%, speaking 83% to 22%. GPU: standby about the same (1.2% and 1.3%), thinking 7.4% to 2.1%. Tests: 473 passed, 1 skipped; desktop program rebuilt. The status bar, reply box and panel stay gold until H2. Not verified: the real mic and Jarvis's voice, moving the HUD on the real desktop, and how it looks over the user's own wallpaper.

## H2. Panel and reply box, no status bar
> Make the panel and the reply box well defined, and match them to the new core.

**Files:** `hud/src/components/HudDrawer.tsx`, `TimerPill.tsx`, `App.tsx`, `styles.css`.

Why the panel looks vague today: the background is 20% see-through, the cut corners also cut off the border, and nearly all the text is gold with few section titles.

- **Panel:** solid dark background and one unbroken cyan outline, corners included.
- **Text:** white for content, gray for details, cyan for titles, orange only for things that need attention.
- **Sections:** Last command, Recent, Timers, Alerts, System (with small bars), Settings.
- **Connection:** a thin line joins the panel or reply box to the core.
- **Status bar:** removed at the user's request; the core shows the state. Right-clicking the core opens the panel, and Ctrl+scroll sets the size. Only the red cloud warning and a running timer still appear under the core.
- **Two kinds of red:** solid red fill is only for the cloud warning. Errors use red lines and text.
- Update the click areas if anything moves, or clicks will pass through to the desktop.

**Done when:** the panel is readable on dark and bright wallpaper, long commands do not break it, every button works, and nothing is cut off at 50% size.

**Result:** Built on 2026-12-24 on branch `feat/hud-core`. The bar with the state, size buttons and DIAG is gone. Replies, timers, the cloud warning and the panel use the new design. The panel opens and closes with a right-click on the core and also has a close button; its settings show the HUD size with "Reset size". "Close HUD" at the bottom of the panel closes only the HUD, not Jarvis. The reply box no longer repeats what the user said; the panel shows it. The core is now exactly centered in the window, and `lib.rs` was updated to match. Fixed on the way: the new core was drawn stretched at 100% size with 125% Windows scaling. Checked in a browser with sample data at 100% and 50% size, on dark and bright backgrounds: click, right-click, drag, Ctrl+scroll and nothing cut off. Right-click and Close HUD were also checked in the desktop program with simulated clicks. Tests: 473 passed, 1 skipped, plus the HUD window test; desktop program rebuilt. Not verified: by voice, and with a real mouse over other windows.

## H3. Full-screen window
> Add a second window for full-screen mode and switch between the two. Only the core, status, last reply and confirmation card for now.

**Files:** `hud/src-tauri/src/lib.rs`, `hud/src/main.tsx`, `App.tsx`, new `hud/src/useJarvisSocket.ts` and `hud/src/FullScreen.tsx`.

**Why a second window:** the floating HUD never takes focus, lets clicks through, and saves its own size and position. Stretching it to full screen would fight all of that. The backend already accepts more than one connected window.

- **Shared connection code:** move the WebSocket handling out of `App.tsx` into `useJarvisSocket.ts`, with no change in behavior, and use it in both windows. In the development server only, React connects twice and the closing first connection clears `wsRef`, so clicks do nothing there; only clear it if it still points to the socket that closed.
- **Opening:** a button in the panel opens it on the monitor the HUD is on. Create the window in an `async` command, because creating one in a normal command can freeze the app on Windows.
- **Closing:** Esc or a close button. The HUD must come back however the window closes, including Alt+F4 or a crash.
- **Switching away:** full screen is a normal window, not always on top. When it loses focus, show the floating HUD again without taking focus, so Jarvis and the red warning are never hidden.
- **Confirmation card:** shows the question with "Say yes or no". It has no buttons. Keep it up until the next reply or until listening ends without one, because the normal reply box hides after 4.5 seconds.
- **Screen questions:** Jarvis captures the active window or its monitor, so in full screen it would photograph itself, notes included. Mark the full-screen window with `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so Windows leaves it out. This also means it cannot appear in screenshots or screen sharing.

**Done when:** opening and closing 20 times leaves the HUD in the same place and size with clicks still passing through, Alt+Tab and Alt+F4 behave, and a capture taken in full screen does not contain Jarvis.

**Result:** Built on 2026-12-24 on branch `feat/hud-full-screen`. "Full screen" in the panel opens it; Esc, the Close button or Alt+F4 closes it. The HUD's background loop hides the HUD only while full screen is in front, by asking Windows which window that is. The first version used focus events, which sometimes arrived in the wrong order and left the HUD on top. The yes/no card stays until the next reply, because every way a question can end sends one. Checked in the desktop program with simulated input: 50 rounds of Esc and 10 like Alt+F4 with the HUD unchanged afterwards, switching to another window and back, and captures of the screen and the active window without Jarvis in them. Not verified: a second monitor, and by voice.

## H4. Full-screen panels
> Fill the full-screen mode with panels, using data Jarvis already has, plus notes.

**Files:** `hud/src/FullScreen.tsx`, small panel components, `styles.css`, `backend/daemon.py`, `tests/test_phase3_daemon.py`.

| Panel | Content | Source |
|-------|---------|--------|
| System | CPU, RAM, VRAM, disk free, battery | Already sent |
| Timers | Name and countdown | Already sent |
| Notes | Newest notes and open to-dos, up to 5 of each | **New:** add to the `recent` message |
| Activity | Last 8 commands, local or cloud, status | Existing `/recent?limit=8` |
| AI usage | Calls today, web questions today, cost this month | Already sent |
| Reply speed | Local and AI, typical and slow | Already sent |

- **Notes:** read-only, and sent only to the HUD on this PC, never to the cloud. They must update after a note is added, changed, deleted or undone by voice.
- **Empty panels:** show one short line, such as "No timers", or hide the panel.
- **Layout:** check 1366x768, 1920x1080 and 2560x1440, and Windows display scaling of 100% to 150%.
- **Tests:** the message contains notes and open to-dos, leaves out finished ones, and respects the limit. No cloud calls.

**Done when:** every panel shows live data, nothing overlaps at those sizes, and the new tests pass.

**Result:** Built on 2026-12-24 on branch `feat/hud-full-screen` (`hud/src/components/FullPanels.tsx`). Six panels: system with alerts, timers, notes and to-dos, activity, AI usage and reply speed. `backend/daemon.py` now sends the five newest notes and open to-dos to the HUD on this PC. A finished timer can be dismissed here too. Nothing overlaps or runs off the screen at 1366x768 (100%, 125%, 150%), 1920x1080 (100%, 150%) and 2560x1440 (100%, 150%) with a five-line reply; on the smallest, timers and notes scroll. CPU with full screen open: 27% of one core on standby, 40% while thinking. Tests: 474 passed, 1 skipped, plus the HUD window test; desktop program rebuilt. Not verified: with real notes, and by voice.

---

## H5. Closer to the pictures
> Redraw the core to match the chosen picture, turn full screen into a control centre around the same core, and add color palettes.

**Files:** `hud/src/core/` (drawing), `hud/src/palette.ts`, `JarvisCore.tsx`, `TechBackground.tsx`, `PalettePicker.tsx`, `FullPanels.tsx`, `FullScreen.tsx`, `styles.css`, `lib.rs`, `backend/daemon.py`, `backend/db/repository.py`, `tests/test_phase3_daemon.py`.

- **Core:** the detail is drawn once per size and color into layers, and each frame only turns and blends them. The bright dashed ring still shows CPU, RAM and VRAM. Errors are red in every palette.
- **Control centre:** usage limits, today, system pulse, waiting on you, spend today, abilities and activity, on a honeycomb background with slow lights. Only real data is shown.
- **Palettes:** Cyan, Blue, Ember and Ice. Chosen in full screen or the panel, shared by both windows and remembered.
- **Data:** the daemon adds today's commands, success and spending, its uptime, and which abilities are on.

**Result:** Built on 2026-12-24 on branch `feat/hud-full-screen`. Checked in a browser with sample data at 1366x768 (100%, 125%, 150%), 1920x1080 (100%, 150%) and 2560x1440 (100%, 150%): nothing overlaps or runs off the screen, and longer lists scroll. All four palettes and the red error state were checked. In the desktop program: full screen opens, is still marked to be left out of captures, a palette chosen there reaches the floating HUD, an open question stays up, the red warning shows, and the HUD stops drawing while hidden. CPU with a video playing: the floating HUD uses no more than before; full screen uses 58% of one core on standby (48% before) and 84% while speaking (58% before). Tests: 476 passed, 1 skipped, plus the HUD window test; desktop program rebuilt. Not repeated on this build: opening and closing many times, and a real capture taken in full screen; that code did not change. Not verified: by voice, with real notes and costs, and two monitors.

---

## Later, each needs its own OK
- **"Full screen" by voice:** changes `backend/router/`.
- **Clickable yes and no:** a new way through the confirmation gate, so it needs a safety review.
- **Weather, news or typed chat:** new backend work, and possibly cloud cost.
- **Startup animation** and a **countdown ring** around the core for timers.

## Real-device checks
- [ ] Core follows the real mic and Jarvis's voice
- [ ] HUD stays smooth while a game or video is running
- [ ] Red warning is visible in both modes, and after switching away from full screen
- [ ] Two monitors: full screen opens on the HUD's monitor, and closing it restores the HUD
- [ ] "Open VS Code" while in full screen: the app can be reached
- [ ] "What's on my screen" in full screen describes what is behind Jarvis, not Jarvis

## References
- [Film Jarvis hologram, by its effects lead](https://mattebb.cargo.site/Avengers-Age-of-Ultron)
- [Avengers HUD designer interview](https://www.pushing-pixels.org/?p=7447): avoid random circles and text
- [Tauri window docs](https://docs.rs/tauri/2/tauri/webview/struct.WebviewWindowBuilder.html): freeze risk on Windows
- [Leaving a window out of captures](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity): needs Windows 10 version 2004 or newer
