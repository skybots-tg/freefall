//! API keys live in Windows Credential Manager ("Freefall/<ENV NAME>").
//!
//! The panel can save, replace and delete a key and sees only its last four
//! characters. Full keys leave this module in one place: as environment
//! variables of the brain process the app starts.

use serde::Serialize;

/// Environment variables the brain reads, in the order the settings show them.
pub const KEY_ENVS: &[(&str, &str)] = &[
    ("OPENROUTER_API_KEY", "OpenRouter"),
    ("OPENAI_API_KEY", "OpenAI"),
    ("GEMINI_API_KEY", "Google Gemini"),
    ("ANTHROPIC_API_KEY", "Anthropic"),
    ("OPENAI_COMPATIBLE_API_KEY", "OpenAI-compatible"),
];

const PREFIX: &str = "Freefall/";

#[derive(Serialize)]
pub struct KeyInfo {
    env: &'static str,
    vendor: &'static str,
    saved: bool,
    hint: Option<String>,
}

fn known(env: &str) -> Result<&'static str, String> {
    KEY_ENVS
        .iter()
        .find(|(e, _)| *e == env)
        .map(|(e, _)| *e)
        .ok_or_else(|| format!("unknown key {env}"))
}

fn hint(secret: &str) -> String {
    let tail: String = secret.chars().rev().take(4).collect::<Vec<_>>().into_iter().rev().collect();
    format!("…{tail}")
}

/// Saved keys as (env, value) pairs, for the brain's environment.
pub fn saved() -> Vec<(&'static str, String)> {
    KEY_ENVS
        .iter()
        .filter_map(|(env, _)| imp::read(&format!("{PREFIX}{env}")).map(|v| (*env, v)))
        .collect()
}

#[tauri::command]
pub fn key_status() -> Vec<KeyInfo> {
    KEY_ENVS
        .iter()
        .map(|(env, vendor)| {
            let value = imp::read(&format!("{PREFIX}{env}"));
            KeyInfo { env, vendor, saved: value.is_some(), hint: value.as_deref().map(hint) }
        })
        .collect()
}

#[tauri::command]
pub fn save_key(app: tauri::AppHandle, env: String, value: String) -> Result<(), String> {
    let env = known(&env)?;
    let value = value.trim();
    if value.is_empty() {
        return Err("empty key".into());
    }
    if value.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("a key has no spaces or line breaks".into());
    }
    imp::write(&format!("{PREFIX}{env}"), value)?;
    crate::brain::prewarm_soon(&app); // the waiting brain gets the new key
    Ok(())
}

#[tauri::command]
pub fn delete_key(app: tauri::AppHandle, env: String) -> Result<(), String> {
    let env = known(&env)?;
    imp::delete(&format!("{PREFIX}{env}"))?;
    crate::brain::prewarm_soon(&app);
    Ok(())
}

#[cfg(windows)]
mod imp {
    use std::ptr::null_mut;
    use windows_sys::Win32::Foundation::{GetLastError, ERROR_NOT_FOUND, FILETIME};
    use windows_sys::Win32::Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
    };

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn write(target: &str, secret: &str) -> Result<(), String> {
        let mut target_w = wide(target);
        let mut user_w = wide("freefall");
        let blob = secret.as_bytes();
        let cred = CREDENTIALW {
            Flags: 0,
            Type: CRED_TYPE_GENERIC,
            TargetName: target_w.as_mut_ptr(),
            Comment: null_mut(),
            LastWritten: FILETIME { dwLowDateTime: 0, dwHighDateTime: 0 },
            CredentialBlobSize: blob.len() as u32,
            CredentialBlob: blob.as_ptr() as *mut u8,
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount: 0,
            Attributes: null_mut(),
            TargetAlias: null_mut(),
            UserName: user_w.as_mut_ptr(),
        };
        // SAFETY: every pointer in `cred` outlives the call; CredWriteW copies the data.
        if unsafe { CredWriteW(&cred, 0) } == 0 {
            return Err(format!("Credential Manager refused the key (error {})", unsafe { GetLastError() }));
        }
        Ok(())
    }

    pub fn read(target: &str) -> Option<String> {
        let target_w = wide(target);
        let mut p: *mut CREDENTIALW = null_mut();
        // SAFETY: on success CredReadW allocates `p`, which we free with CredFree below.
        if unsafe { CredReadW(target_w.as_ptr(), CRED_TYPE_GENERIC, 0, &mut p) } == 0 || p.is_null() {
            return None;
        }
        let bytes = unsafe {
            let c = &*p;
            std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize).to_vec()
        };
        unsafe { CredFree(p as *const _) };
        String::from_utf8(bytes).ok().filter(|s| !s.is_empty())
    }

    pub fn delete(target: &str) -> Result<(), String> {
        let target_w = wide(target);
        if unsafe { CredDeleteW(target_w.as_ptr(), CRED_TYPE_GENERIC, 0) } == 0 {
            let err = unsafe { GetLastError() };
            if err != ERROR_NOT_FOUND {
                return Err(format!("Credential Manager could not delete the key (error {err})"));
            }
        }
        Ok(())
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn write(_target: &str, _secret: &str) -> Result<(), String> {
        Err("key storage is implemented for Windows only".into())
    }
    pub fn read(_target: &str) -> Option<String> {
        None
    }
    pub fn delete(_target: &str) -> Result<(), String> {
        Ok(())
    }
}
