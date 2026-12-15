//! Start with Windows: a value under HKCU\Software\Microsoft\Windows\CurrentVersion\Run that opens Freefall in the tray.
//! Debug builds never touch it, so a dev build cannot end up in the user's startup list.

#[cfg(windows)]
pub fn apply(on: bool) -> Result<(), String> {
    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS};
    use windows_sys::Win32::System::Registry::{RegDeleteKeyValueW, RegSetKeyValueW, HKEY_CURRENT_USER, REG_SZ};

    if cfg!(debug_assertions) {
        return Ok(());
    }
    let wide = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<u16>>();
    let key = wide("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
    let name = wide("Freefall");
    if on {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let value = wide(&format!("\"{}\" --autostart", exe.display()));
        let bytes = (value.len() * 2) as u32;
        // SAFETY: all strings are NUL-terminated UTF-16 that outlive the call.
        let rc = unsafe {
            RegSetKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), name.as_ptr(), REG_SZ, value.as_ptr().cast(), bytes)
        };
        if rc != ERROR_SUCCESS {
            return Err(format!("could not add Freefall to startup (error {rc})"));
        }
    } else {
        // SAFETY: as above.
        let rc = unsafe { RegDeleteKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), name.as_ptr()) };
        if rc != ERROR_SUCCESS && rc != ERROR_FILE_NOT_FOUND {
            return Err(format!("could not remove Freefall from startup (error {rc})"));
        }
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn apply(_on: bool) -> Result<(), String> {
    Ok(())
}
