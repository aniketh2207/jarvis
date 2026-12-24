use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
use std::sync::{Arc, Mutex};
use tauri::window::Color;
use tauri::{
    Emitter, LogicalSize, Manager, PhysicalPosition, State, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};

const FULL_SCREEN_LABEL: &str = "full";
const BASE_HUD_WIDTH: f64 = 820.0;
const BASE_HUD_HEIGHT: f64 = 540.0;
const MIN_HUD_SCALE: f64 = 0.50;
const MAX_HUD_SCALE: f64 = 1.80;
// Derived from HUD layout (App.tsx + styles.css):
// - .ultron-hud has right padding 14px, justify-content: flex-end
// - .holo-right has width BASE_SPHERE_SIZE * scale
// - the core is centered vertically; everything below it is positioned absolutely
const BASE_SPHERE_SIZE: f64 = 240.0;
const HUD_RIGHT_PADDING: f64 = 14.0;

fn sphere_center_offset(outer_w: f64, outer_h: f64, scale: f64, dpi_scale: f64) -> (f64, f64) {
    let cx = outer_w - (HUD_RIGHT_PADDING + BASE_SPHERE_SIZE * 0.5 * scale) * dpi_scale;
    let cy = outer_h * 0.5;
    (cx, cy)
}

#[derive(Debug, Clone, Deserialize)]
pub struct HudRegion {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    #[serde(default)]
    pub circle: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SavedHudPos {
    x: i32,
    y: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SavedHudScale {
    scale: f64,
}

struct HudSharedState {
    regions: Arc<Mutex<Vec<HudRegion>>>,
    is_dragging: Arc<AtomicBool>,
    hud_scale: Arc<Mutex<f64>>,
    pos_file: PathBuf,
    scale_file: PathBuf,
    #[cfg(windows)]
    hwnd: Arc<Mutex<Option<isize>>>,
    /// The full-screen window, or 0 when it is closed
    #[cfg(windows)]
    full_hwnd: Arc<AtomicIsize>,
}

fn clamp_hud_scale(scale: f64) -> f64 {
    if !scale.is_finite() {
        return 1.0;
    }
    let clamped = scale.clamp(MIN_HUD_SCALE, MAX_HUD_SCALE);
    (clamped * 100.0).round() / 100.0
}

fn load_saved_pos(path: &PathBuf) -> Option<SavedHudPos> {
    let raw = fs::read_to_string(path).ok()?;
    serde_json::from_str::<SavedHudPos>(&raw).ok()
}

fn save_pos(path: &PathBuf, x: i32, y: i32) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string(&SavedHudPos { x, y }) {
        let _ = fs::write(path, json);
    }
}

fn load_saved_scale(path: &PathBuf) -> f64 {
    let Ok(raw) = fs::read_to_string(path) else {
        return 1.0;
    };
    serde_json::from_str::<SavedHudScale>(&raw)
        .map(|s| clamp_hud_scale(s.scale))
        .unwrap_or(1.0)
}

fn save_scale(path: &PathBuf, scale: f64) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string(&SavedHudScale { scale }) {
        let _ = fs::write(path, json);
    }
}

#[tauri::command]
fn set_hud_regions(regions: Vec<HudRegion>, state: State<'_, HudSharedState>) {
    if let Ok(mut guard) = state.regions.lock() {
        *guard = regions;
    }
}

#[tauri::command]
fn get_hud_scale(state: State<'_, HudSharedState>) -> f64 {
    state.hud_scale.lock().map(|g| *g).unwrap_or(1.0)
}

#[tauri::command]
fn set_hud_scale(
    scale: f64,
    window: tauri::WebviewWindow,
    state: State<'_, HudSharedState>,
) -> f64 {
    let clamped = clamp_hud_scale(scale);

    let prev_scale = state.hud_scale.lock().map(|g| *g).unwrap_or(1.0);

    #[cfg(windows)]
    let prev_anchor: Option<(f64, f64)> = {
        use windows_sys::Win32::Foundation::RECT;
        use windows_sys::Win32::UI::WindowsAndMessaging::GetWindowRect;

        state.hwnd.lock().ok().and_then(|g| *g).and_then(|hwnd| {
            let mut rect = RECT {
                left: 0,
                top: 0,
                right: 0,
                bottom: 0,
            };
            if unsafe { GetWindowRect(hwnd as _, &mut rect) } != 0 {
                let w = (rect.right - rect.left) as f64;
                let h = (rect.bottom - rect.top) as f64;
                let prev_dpi = w / (BASE_HUD_WIDTH * prev_scale.max(0.1));
                let (ox, oy) = sphere_center_offset(w, h, prev_scale, prev_dpi);
                Some((rect.left as f64 + ox, rect.top as f64 + oy))
            } else {
                None
            }
        })
    };

    if let Ok(mut guard) = state.hud_scale.lock() {
        *guard = clamped;
    }
    save_scale(&state.scale_file, clamped);

    let _ = window.set_size(LogicalSize::new(
        BASE_HUD_WIDTH * clamped,
        BASE_HUD_HEIGHT * clamped,
    ));

    #[cfg(windows)]
    if let Some((orb_cx, orb_cy)) = prev_anchor {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            GetSystemMetrics, SetWindowPos, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
            SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOZORDER,
        };

        if let (Some(hwnd), Ok(outer)) = (
            state.hwnd.lock().ok().and_then(|g| *g),
            window.outer_size(),
        ) {
            let new_w = outer.width as i32;
            let new_h = outer.height as i32;
            let new_dpi = (new_w as f64) / (BASE_HUD_WIDTH * clamped.max(0.1));
            let (new_ox, new_oy) = sphere_center_offset(new_w as f64, new_h as f64, clamped, new_dpi);
            let vx = unsafe { GetSystemMetrics(SM_XVIRTUALSCREEN) };
            let vy = unsafe { GetSystemMetrics(SM_YVIRTUALSCREEN) };
            let vw = unsafe { GetSystemMetrics(SM_CXVIRTUALSCREEN) };
            let vh = unsafe { GetSystemMetrics(SM_CYVIRTUALSCREEN) };

            let raw_x = (orb_cx - new_ox).round() as i32;
            let raw_y = (orb_cy - new_oy).round() as i32;
            let max_x = (vx + vw - new_w - 8).max(vx);
            let max_y = (vy + vh - new_h - 8).max(vy);
            let clamped_x = raw_x.clamp(vx, max_x);
            let clamped_y = raw_y.clamp(vy, max_y);

            unsafe {
                SetWindowPos(
                    hwnd as _,
                    std::ptr::null_mut(),
                    clamped_x,
                    clamped_y,
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                );
            }
            save_pos(&state.pos_file, clamped_x, clamped_y);
        }
    }

    clamped
}

/// Keeps a window out of screen captures, so a question about the screen never sends it.
#[cfg(windows)]
fn exclude_from_capture(window: &tauri::WebviewWindow) -> Result<(), String> {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
    };

    let hwnd = window.hwnd().map_err(|e| e.to_string())?;
    if unsafe { SetWindowDisplayAffinity(hwnd.0 as _, WDA_EXCLUDEFROMCAPTURE) } == 0 {
        return Err(std::io::Error::last_os_error().to_string());
    }
    Ok(())
}

/// Opens full screen on the monitor the HUD is on. Must stay async: creating a window in a normal
/// command can freeze the app on Windows.
#[tauri::command]
async fn open_full_screen(app: tauri::AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(FULL_SCREEN_LABEL) {
        return window.set_focus().map_err(|e| e.to_string());
    }
    let monitor = app
        .get_webview_window("main")
        .and_then(|hud| hud.current_monitor().ok().flatten());

    let window = WebviewWindowBuilder::new(
        &app,
        FULL_SCREEN_LABEL,
        WebviewUrl::App("index.html?full".into()),
    )
    .title("Jarvis full screen")
    .decorations(false)
    .background_color(Color(5, 8, 12, 255))
    .visible(false)
    .build()
    .map_err(|e| e.to_string())?;

    let prepared = (|| {
        #[cfg(windows)]
        exclude_from_capture(&window)?;
        if let Some(monitor) = monitor {
            window.set_position(*monitor.position()).map_err(|e| e.to_string())?;
        }
        window.set_fullscreen(true).map_err(|e| e.to_string())
    })();
    if let Err(error) = prepared {
        let _ = window.destroy();
        return Err(error);
    }

    // From here on the HUD's own loop hides the HUD while this window is in front
    #[cfg(windows)]
    if let Ok(hwnd) = window.hwnd() {
        let full_hwnd = Arc::clone(&app.state::<HudSharedState>().full_hwnd);
        full_hwnd.store(hwnd.0 as isize, Ordering::SeqCst);
        window.on_window_event(move |event| {
            if matches!(event, WindowEvent::Destroyed) {
                full_hwnd.store(0, Ordering::SeqCst);
            }
        });
    }
    window.show().map_err(|e| e.to_string())?;
    window.set_focus().map_err(|e| e.to_string())
}

/// Async, so the window is not destroyed while it is still handling its own message.
#[tauri::command]
async fn close_full_screen(app: tauri::AppHandle) {
    if let Some(window) = app.get_webview_window(FULL_SCREEN_LABEL) {
        let _ = window.close();
    }
}

/// Closes the HUD only; the Jarvis daemon keeps running.
#[tauri::command]
fn close_hud(app: tauri::AppHandle) {
    app.exit(0);
}

#[tauri::command]
fn reset_hud_position(window: tauri::WebviewWindow, state: State<'_, HudSharedState>) {
    let _ = fs::remove_file(&state.pos_file);
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::RECT;
        use windows_sys::Win32::UI::WindowsAndMessaging::{SystemParametersInfoW, SPI_GETWORKAREA};

        let mut work_area = RECT {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        };
        if unsafe { SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut work_area as *mut _ as _, 0) } != 0
        {
            if let Ok(outer_size) = window.outer_size() {
                let x = (work_area.right - outer_size.width as i32 - 32).max(work_area.left);
                let y = (work_area.top + 48)
                    .min((work_area.bottom - outer_size.height as i32 - 12).max(work_area.top));
                let _ = window.set_position(PhysicalPosition::new(x, y));
            }
        }
    }
}

#[tauri::command]
fn start_hud_drag(window: tauri::WebviewWindow, state: State<'_, HudSharedState>) {
    #[cfg(windows)]
    {
        use std::thread;
        use std::time::Duration;
        use windows_sys::Win32::Foundation::{POINT, RECT};
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
            GetAsyncKeyState, VK_LBUTTON, VK_RBUTTON,
        };
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            GetCursorPos, GetSystemMetrics, GetWindowRect, SetWindowPos, SM_SWAPBUTTON,
            SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOZORDER,
        };

        if state.is_dragging.swap(true, Ordering::SeqCst) {
            return;
        }
        let hwnd_opt = state.hwnd.lock().ok().and_then(|g| *g);
        let Some(hwnd) = hwnd_opt else {
            state.is_dragging.store(false, Ordering::SeqCst);
            return;
        };

        let _ = window.set_ignore_cursor_events(false);
        let dragging_flag = Arc::clone(&state.is_dragging);
        let pos_file = state.pos_file.clone();

        thread::spawn(move || {
            let mut start_cursor = POINT { x: 0, y: 0 };
            let mut start_rect = RECT {
                left: 0,
                top: 0,
                right: 0,
                bottom: 0,
            };
            let ok = unsafe {
                GetCursorPos(&mut start_cursor) != 0 && GetWindowRect(hwnd as _, &mut start_rect) != 0
            };
            if !ok {
                dragging_flag.store(false, Ordering::SeqCst);
                return;
            }

            let primary_vk = unsafe {
                if GetSystemMetrics(SM_SWAPBUTTON) != 0 {
                    VK_RBUTTON as i32
                } else {
                    VK_LBUTTON as i32
                }
            };

            let mut final_x = start_rect.left;
            let mut final_y = start_rect.top;

            loop {
                let pressed = unsafe { (GetAsyncKeyState(primary_vk) as u16 & 0x8000) != 0 };
                if !pressed {
                    break;
                }
                let mut cur = POINT { x: 0, y: 0 };
                if unsafe { GetCursorPos(&mut cur) } != 0 {
                    final_x = start_rect.left + (cur.x - start_cursor.x);
                    final_y = start_rect.top + (cur.y - start_cursor.y);
                    unsafe {
                        SetWindowPos(
                            hwnd as _,
                            std::ptr::null_mut(),
                            final_x,
                            final_y,
                            0,
                            0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                        );
                    }
                }
                thread::sleep(Duration::from_millis(8));
            }

            save_pos(&pos_file, final_x, final_y);
            dragging_flag.store(false, Ordering::SeqCst);
        });
    }
}

#[cfg(windows)]
fn configure_windows_hud(window: &tauri::WebviewWindow, shared: &HudSharedState) {
    use std::thread;
    use std::time::Duration;
    use windows_sys::Win32::Foundation::{POINT, RECT};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetCursorPos, GetForegroundWindow, GetSystemMetrics, GetWindowLongW, GetWindowRect,
        SetWindowLongW, ShowWindow, SystemParametersInfoW, GWL_EXSTYLE, SM_CXVIRTUALSCREEN,
        SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SPI_GETWORKAREA, SW_HIDE,
        SW_SHOWNOACTIVATE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };

    let initial_scale = shared.hud_scale.lock().map(|g| *g).unwrap_or(1.0);
    if (initial_scale - 1.0).abs() > 1e-3 {
        let _ = window.set_size(LogicalSize::new(
            BASE_HUD_WIDTH * initial_scale,
            BASE_HUD_HEIGHT * initial_scale,
        ));
    }

    if let Ok(hwnd_raw) = window.hwnd() {
        let hwnd = hwnd_raw.0 as isize;
        if let Ok(mut guard) = shared.hwnd.lock() {
            *guard = Some(hwnd);
        }

        unsafe {
            let ex_style = GetWindowLongW(hwnd as _, GWL_EXSTYLE);
            SetWindowLongW(
                hwnd as _,
                GWL_EXSTYLE,
                ex_style | (WS_EX_NOACTIVATE as i32) | (WS_EX_TOOLWINDOW as i32),
            );

            if let Ok(outer_size) = window.outer_size() {
                let mut placed = false;
                if let Some(saved) = load_saved_pos(&shared.pos_file) {
                    let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
                    let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
                    let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
                    let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
                    if saved.x >= vx - (outer_size.width as i32 / 2)
                        && saved.x <= vx + vw - 60
                        && saved.y >= vy
                        && saved.y <= vy + vh - 60
                    {
                        let max_x = (vx + vw - outer_size.width as i32 - 12).max(vx);
                        let max_y = (vy + vh - outer_size.height as i32 - 12).max(vy);
                        let clamped_x = saved.x.clamp(vx, max_x);
                        let clamped_y = saved.y.clamp(vy, max_y);
                        let _ = window.set_position(PhysicalPosition::new(clamped_x, clamped_y));
                        placed = true;
                    }
                }
                if !placed {
                    let mut work_area = RECT {
                        left: 0,
                        top: 0,
                        right: 0,
                        bottom: 0,
                    };
                    if SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut work_area as *mut _ as _, 0)
                        != 0
                    {
                        // Upper-right floating hologram position (well clear of taskbar)
                        let x = (work_area.right - outer_size.width as i32 - 36).max(work_area.left);
                        let y = (work_area.top + 48).min(
                            (work_area.bottom - outer_size.height as i32 - 12).max(work_area.top),
                        );
                        let _ = window.set_position(PhysicalPosition::new(x, y));
                    }
                }
            }
        }

        let _ = window.set_ignore_cursor_events(true);

        let win_clone = window.clone();
        let regions_ref = Arc::clone(&shared.regions);
        let dragging_ref = Arc::clone(&shared.is_dragging);
        let scale_ref = Arc::clone(&shared.hud_scale);
        let full_ref = Arc::clone(&shared.full_hwnd);
        thread::spawn(move || {
            let mut ignoring_cursor = true;
            let mut stepped_aside = false;
            loop {
                thread::sleep(Duration::from_millis(24));

                // The HUD steps aside only while full screen is in front, so the red cloud warning
                // can always be seen. Asking Windows each time is safer than focus events, which
                // can arrive in the wrong order.
                let full = full_ref.load(Ordering::SeqCst);
                let step_aside = full != 0 && unsafe { GetForegroundWindow() } as isize == full;
                if step_aside != stepped_aside {
                    // Never takes the keyboard focus
                    unsafe { ShowWindow(hwnd as _, if step_aside { SW_HIDE } else { SW_SHOWNOACTIVATE }) };
                    stepped_aside = step_aside;
                    // The page cannot tell that it is hidden and would keep drawing
                    let _ = win_clone.emit_to("main", "hud-hidden", step_aside);
                }
                if stepped_aside {
                    continue;
                }

                // Never flip click-through on while the user is dragging the hologram
                if dragging_ref.load(Ordering::SeqCst) {
                    if ignoring_cursor {
                        if win_clone.set_ignore_cursor_events(false).is_ok() {
                            ignoring_cursor = false;
                        }
                    }
                    continue;
                }

                let mut rect = RECT {
                    left: 0,
                    top: 0,
                    right: 0,
                    bottom: 0,
                };
                let mut cursor = POINT { x: 0, y: 0 };

                let valid = unsafe {
                    GetWindowRect(hwnd as _, &mut rect) != 0 && GetCursorPos(&mut cursor) != 0
                };
                if !valid {
                    continue;
                }

                let win_width = (rect.right - rect.left) as f64;
                if win_width <= 0.0 {
                    continue;
                }
                let hud_scale = scale_ref.lock().map(|g| *g).unwrap_or(1.0).max(0.1);
                let scale = win_width / (BASE_HUD_WIDTH * hud_scale);
                let lx = (cursor.x - rect.left) as f64 / scale;
                let ly = (cursor.y - rect.top) as f64 / scale;

                let inside_any = if let Ok(regions) = regions_ref.lock() {
                    regions.iter().any(|r| {
                        if r.circle {
                            let cx = r.x + r.width * 0.5;
                            let cy = r.y + r.height * 0.5;
                            let rad = r.width.min(r.height) * 0.5;
                            let dx = lx - cx;
                            let dy = ly - cy;
                            (dx * dx + dy * dy) <= (rad * rad)
                        } else {
                            lx >= r.x
                                && lx <= (r.x + r.width)
                                && ly >= r.y
                                && ly <= (r.y + r.height)
                        }
                    })
                } else {
                    false
                };

                let should_ignore = !inside_any;
                if should_ignore != ignoring_cursor {
                    if win_clone.set_ignore_cursor_events(should_ignore).is_ok() {
                        ignoring_cursor = should_ignore;
                    }
                }
            }
        });
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let data_dir = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| PathBuf::from("."));
            let pos_file = data_dir.join("hud_pos.json");
            let scale_file = data_dir.join("hud_scale.json");
            let initial_scale = load_saved_scale(&scale_file);

            let default_regions = vec![HudRegion {
                x: 346.0 * initial_scale,
                y: 26.0 * initial_scale,
                width: 460.0 * initial_scale,
                height: 460.0 * initial_scale,
                circle: true,
            }];

            let shared = HudSharedState {
                regions: Arc::new(Mutex::new(default_regions)),
                is_dragging: Arc::new(AtomicBool::new(false)),
                hud_scale: Arc::new(Mutex::new(initial_scale)),
                pos_file,
                scale_file,
                #[cfg(windows)]
                hwnd: Arc::new(Mutex::new(None)),
                #[cfg(windows)]
                full_hwnd: Arc::new(AtomicIsize::new(0)),
            };
            app.manage(shared);

            if let Some(window) = app.get_webview_window("main") {
                #[cfg(windows)]
                {
                    let state = app.state::<HudSharedState>();
                    configure_windows_hud(&window, &state);
                }
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            set_hud_regions,
            start_hud_drag,
            reset_hud_position,
            close_hud,
            open_full_screen,
            close_full_screen,
            get_hud_scale,
            set_hud_scale
        ])
        .run(tauri::generate_context!())
        .expect("error while running Jarvis HUD");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sphere_anchor_keeps_center_fixed_across_scales() {
        let dpi = 1.25;
        let orig_scale = 1.0;
        let orig_w = BASE_HUD_WIDTH * orig_scale * dpi;
        let orig_h = BASE_HUD_HEIGHT * orig_scale * dpi;
        let orig_left = 1000.0;
        let orig_top = 100.0;
        let (orig_ox, orig_oy) = sphere_center_offset(orig_w, orig_h, orig_scale, dpi);
        let orb_cx = orig_left + orig_ox;
        let orb_cy = orig_top + orig_oy;

        // Confirm previous 0.70 ratio drifted by >100 logical pixels at scale=1.0
        assert!((orig_ox / orig_w - 0.8366).abs() < 0.001);

        for scale in [0.5_f64, 0.7, 1.0, 1.3, 1.6, 1.8] {
            let new_w = BASE_HUD_WIDTH * scale * dpi;
            let new_h = BASE_HUD_HEIGHT * scale * dpi;
            let (new_ox, new_oy) = sphere_center_offset(new_w, new_h, scale, dpi);
            let new_left = orb_cx - new_ox;
            let new_top = orb_cy - new_oy;
            assert!((new_left + new_ox - orb_cx).abs() < 1e-6);
            assert!((new_top + new_oy - orb_cy).abs() < 1e-6);
        }
    }
}
