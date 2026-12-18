use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{Manager, PhysicalPosition, State};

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

struct HudSharedState {
    regions: Arc<Mutex<Vec<HudRegion>>>,
    is_dragging: Arc<AtomicBool>,
    pos_file: PathBuf,
    #[cfg(windows)]
    hwnd: Arc<Mutex<Option<isize>>>,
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

#[tauri::command]
fn set_hud_regions(regions: Vec<HudRegion>, state: State<'_, HudSharedState>) {
    if let Ok(mut guard) = state.regions.lock() {
        *guard = regions;
    }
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
                let x = work_area.right - outer_size.width as i32 - 32;
                let y = work_area.top + 48;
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
                        let clamped_x = saved.x.min(vx + vw - outer_size.width as i32 - 12).max(vx);
                        let clamped_y = saved.y.min(vy + vh - outer_size.height as i32 - 12).max(vy);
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
                        let x = work_area.right - outer_size.width as i32 - 36;
                        let y = work_area.top + 48;
                        let _ = window.set_position(PhysicalPosition::new(x, y));
                    }
                }
            }
        }

        let _ = window.set_ignore_cursor_events(true);

        let win_clone = window.clone();
        let regions_ref = Arc::clone(&shared.regions);
        let dragging_ref = Arc::clone(&shared.is_dragging);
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
                let scale = win_width / 820.0;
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
            let default_regions = vec![HudRegion {
                x: 346.0,
                y: 26.0,
                width: 460.0,
                height: 460.0,
                circle: true,
            }];
            let pos_file = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| PathBuf::from("."))
                .join("hud_pos.json");

            let shared = HudSharedState {
                regions: Arc::new(Mutex::new(default_regions)),
                is_dragging: Arc::new(AtomicBool::new(false)),
                pos_file,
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
            reset_hud_position
        ])
        .run(tauri::generate_context!())
        .expect("error while running Jarvis HUD");
}
