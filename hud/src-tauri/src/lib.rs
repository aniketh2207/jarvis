use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{LogicalSize, Manager, PhysicalPosition, State};

const BASE_HUD_WIDTH: f64 = 820.0;
const BASE_HUD_HEIGHT: f64 = 540.0;
const MIN_HUD_SCALE: f64 = 0.50;
const MAX_HUD_SCALE: f64 = 1.80;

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
                // Anchor on the orb's center on the right side of the HUD layout
                Some((rect.left as f64 + w * 0.70, rect.top as f64 + h * 0.50))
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
            let vx = unsafe { GetSystemMetrics(SM_XVIRTUALSCREEN) };
            let vy = unsafe { GetSystemMetrics(SM_YVIRTUALSCREEN) };
            let vw = unsafe { GetSystemMetrics(SM_CXVIRTUALSCREEN) };
            let vh = unsafe { GetSystemMetrics(SM_CYVIRTUALSCREEN) };

            let raw_x = (orb_cx - (new_w as f64) * 0.70).round() as i32;
            let raw_y = (orb_cy - (new_h as f64) * 0.50).round() as i32;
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
        GetCursorPos, GetSystemMetrics, GetWindowLongW, GetWindowRect, SetWindowLongW,
        SystemParametersInfoW, GWL_EXSTYLE, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
        SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SPI_GETWORKAREA, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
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
        thread::spawn(move || {
            let mut ignoring_cursor = true;
            loop {
                thread::sleep(Duration::from_millis(24));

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
            get_hud_scale,
            set_hud_scale
        ])
        .run(tauri::generate_context!())
        .expect("error while running Jarvis HUD");
}
