use serde::Deserialize;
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

struct HudSharedState {
    regions: Arc<Mutex<Vec<HudRegion>>>,
    #[cfg(windows)]
    hwnd: Arc<Mutex<Option<isize>>>,
}

#[tauri::command]
fn set_hud_regions(regions: Vec<HudRegion>, state: State<'_, HudSharedState>) {
    if let Ok(mut guard) = state.regions.lock() {
        *guard = regions;
    }
}

#[tauri::command]
fn start_hud_drag(state: State<'_, HudSharedState>) {
    #[cfg(windows)]
    {
        use std::thread;
        use std::time::Duration;
        use windows_sys::Win32::Foundation::{POINT, RECT};
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_LBUTTON};
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            GetCursorPos, GetWindowRect, SetWindowPos, SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOZORDER,
        };

        let hwnd_opt = state.hwnd.lock().ok().and_then(|g| *g);
        let Some(hwnd) = hwnd_opt else {
            return;
        };

        thread::spawn(move || {
            let mut start_cursor = POINT { x: 0, y: 0 };
            let mut start_rect = RECT {
                left: 0,
                top: 0,
                right: 0,
                bottom: 0,
            };
            unsafe {
                if GetCursorPos(&mut start_cursor) == 0 || GetWindowRect(hwnd as _, &mut start_rect) == 0
                {
                    return;
                }
            }

            loop {
                let pressed = unsafe { (GetAsyncKeyState(VK_LBUTTON as i32) as u16 & 0x8000) != 0 };
                if !pressed {
                    break;
                }
                let mut cur = POINT { x: 0, y: 0 };
                if unsafe { GetCursorPos(&mut cur) } != 0 {
                    let nx = start_rect.left + (cur.x - start_cursor.x);
                    let ny = start_rect.top + (cur.y - start_cursor.y);
                    unsafe {
                        SetWindowPos(
                            hwnd as _,
                            std::ptr::null_mut(),
                            nx,
                            ny,
                            0,
                            0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                        );
                    }
                }
                thread::sleep(Duration::from_millis(12));
            }
        });
    }
}

#[cfg(windows)]
fn configure_windows_hud(window: &tauri::WebviewWindow, shared: &HudSharedState) {
    use std::thread;
    use std::time::Duration;
    use windows_sys::Win32::Foundation::{POINT, RECT};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetCursorPos, GetWindowLongW, GetWindowRect, SetWindowLongW, SystemParametersInfoW,
        GWL_EXSTYLE, SPI_GETWORKAREA, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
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

            // Position cleanly in the bottom-right corner above the Windows taskbar
            let mut work_area = RECT {
                left: 0,
                top: 0,
                right: 0,
                bottom: 0,
            };
            if SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut work_area as *mut _ as _, 0) != 0 {
                if let Ok(outer_size) = window.outer_size() {
                    let margin_x = 16;
                    let margin_y = 12;
                    let x = work_area.right - outer_size.width as i32 - margin_x;
                    let y = work_area.bottom - outer_size.height as i32 - margin_y;
                    let _ = window.set_position(PhysicalPosition::new(x, y));
                }
            }
        }

        // Start click-through on all transparent pixels
        let _ = window.set_ignore_cursor_events(true);

        let win_clone = window.clone();
        let regions_ref = Arc::clone(&shared.regions);
        thread::spawn(move || {
            let mut ignoring_cursor = true;
            loop {
                thread::sleep(Duration::from_millis(28));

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
                let scale = win_width / 580.0;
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
    let default_regions = vec![HudRegion {
        x: 396.0,
        y: 226.0,
        width: 170.0,
        height: 170.0,
        circle: true,
    }];
    let shared = HudSharedState {
        regions: Arc::new(Mutex::new(default_regions)),
        #[cfg(windows)]
        hwnd: Arc::new(Mutex::new(None)),
    };

    tauri::Builder::default()
        .manage(shared)
        .invoke_handler(tauri::generate_handler![set_hud_regions, start_hud_drag])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                #[cfg(windows)]
                {
                    let state = app.state::<HudSharedState>();
                    configure_windows_hud(&window, &state);
                }
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running Jarvis HUD");
}
