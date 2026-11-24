// Реализация для Windows: хук клавиатуры (WH_KEYBOARD_LL), SendInput, Win32-окно плашки,
// медиасессии SMTC, UI Automation для чтения текстового поля.
pub mod keyboard;
pub mod learn;
pub mod media;
pub mod overlay;

use std::path::PathBuf;

/// %APPDATA%\io.skriptly.desktop — то же, что app_config_dir(), но доступно до setup().
pub fn config_base() -> PathBuf {
    let base = std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    base.join("io.skriptly.desktop")
}

/// Окно в фокусе: (путь к exe, заголовок окна). Для target_app — куда вставим текст.
pub fn foreground_app() -> Option<(String, String)> {
    use windows::core::PWSTR;
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::Threading::{
        OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW, GetWindowThreadProcessId};

    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.0.is_null() {
            return None;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid == 0 {
            return None;
        }
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut buf = [0u16; 1024];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(process, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut len).is_ok();
        let _ = CloseHandle(process);
        if !ok {
            return None;
        }
        let exe = String::from_utf16_lossy(&buf[..len as usize]);
        let mut title = [0u16; 512];
        let n = GetWindowTextW(hwnd, &mut title).max(0) as usize;
        Some((exe, String::from_utf16_lossy(&title[..n])))
    }
}
