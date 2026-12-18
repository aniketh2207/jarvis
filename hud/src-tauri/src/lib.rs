use tauri::{Manager, PhysicalPosition};

#[cfg(windows)]
fn configure_windows_hud(window: &tauri::WebviewWindow) {
    use std::thread;
    use std::time::Duration;
    use windows_sys::Win32::Foundation::{POINT, RECT};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetCursorPos, GetWindowLongW, GetWindowRect, SetWindowLongW, SystemParametersInfoW,
        GWL_EXSTYLE, SPI_GETWORKAREA, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };

    if let Ok(hwnd_raw) = window.hwnd() {
        let hwnd = hwnd_raw.0 as isize;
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
                    let margin_x = 18;
                    let margin_y = 14;
                    let x = work_area.right - outer_size.width as i32 - margin_x;
                    let y = work_area.bottom - outer_size.height as i32 - margin_y;
                    let _ = window.set_position(PhysicalPosition::new(x, y));
                }
            }
        }

        // Start click-through on all transparent pixels
        let _ = window.set_ignore_cursor_events(true);

        let win_clone = window.clone();
        thread::spawn(move || {
            let mut ignoring_cursor = true;
            loop {
                thread::sleep(Duration::from_millis(30));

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
                let scale = win_width / 430.0;
                let orb_cx = rect.right as f64 - (56.0 * scale);
                let orb_cy = rect.top as f64 + (75.0 * scale);
                let orb_radius = 48.0 * scale;

                let dx = cursor.x as f64 - orb_cx;
                let dy = cursor.y as f64 - orb_cy;
                let inside_orb = (dx * dx + dy * dy) <= (orb_radius * orb_radius);
                let should_ignore = !inside_orb;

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
            if let Some(window) = app.get_webview_window("main") {
                #[cfg(windows)]
                configure_windows_hud(&window);
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running Jarvis HUD");
}
