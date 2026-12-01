use agy2_core::Agy2Engine;
use serde_json::{json, Value};
use std::path::PathBuf;
use tauri::Manager;

/// Bundled pure-public compact float32 fund lakehouse (0 personal data, ~1.5 MB).
/// Generated before build via `scripts/build_daily_public_bundle.py --skip-network --output-dir mobile/src-tauri/resources`.
static SEED_COMPACT_BUNDLE: &[u8] = include_bytes!("../resources/agy2-mobile-compact-v1.tar.gz");

#[tauri::command]
fn agy2_api(
    engine: tauri::State<'_, Agy2Engine>,
    method: String,
    url: String,
    body: Option<String>,
) -> Result<Value, String> {
    engine.dispatch(&method, &url, body.as_deref())
}

/// 无头后台简报实算入口（供 Android WorkManager 经 JNI 直接调用，无需拉起 WebView）
pub fn compute_headless_briefing_json(data_dir: PathBuf, slot: &str) -> String {
    let clean_slot = match slot.trim() {
        "pre_market" => "pre_market",
        "midday" => "midday",
        _ => "pre_close",
    };
    let engine = match Agy2Engine::from_tar_gz_bytes(SEED_COMPACT_BUNDLE, data_dir.clone()) {
        Ok(e) => e,
        Err(err) => {
            return json!({"ok": false, "error": err}).to_string();
        }
    };
    let prefs = agy2_core::briefing::load_preferences(&data_dir);
    let mask = prefs["mask_amounts_in_notification"].as_bool().unwrap_or(true);
    let req_body = json!({
        "slot": clean_slot,
        "force_refresh": true
    })
    .to_string();
    match engine.dispatch("POST", "/api/v1/briefings/generate", Some(&req_body)) {
        Ok(card) => {
            let title = card["notification_preview"]["title"]
                .as_str()
                .unwrap_or("AGY2 智投简报")
                .to_string();
            let body = if mask {
                card["notification_preview"]["body_masked"].as_str()
            } else {
                card["notification_preview"]["body_full"].as_str()
            }
            .or_else(|| card["headline"].as_str())
            .unwrap_or("")
            .to_string();
            json!({
                "ok": true,
                "briefing_id": card["briefing_id"],
                "slot": clean_slot,
                "title": title,
                "body": body,
                "headline": card["headline"],
                "action_verdict": card["action_verdict"],
                "data_quality": card["data_quality"],
            })
            .to_string()
        }
        Err(err) => json!({"ok": false, "error": err}).to_string(),
    }
}

#[cfg(target_os = "android")]
#[no_mangle]
pub extern "system" fn Java_com_agy2_fundadvisory_BriefingBridge_computeBriefingJson<'local>(
    mut env: jni::JNIEnv<'local>,
    _class: jni::objects::JClass<'local>,
    data_dir: jni::objects::JString<'local>,
    slot: jni::objects::JString<'local>,
) -> jni::sys::jstring {
    let dir_str: String = env
        .get_string(&data_dir)
        .map(|s| s.into())
        .unwrap_or_default();
    let slot_str: String = env
        .get_string(&slot)
        .map(|s| s.into())
        .unwrap_or_else(|_| "pre_close".to_string());
    let out_json = compute_headless_briefing_json(PathBuf::from(dir_str), &slot_str);
    env.new_string(out_json)
        .map(|s| s.into_raw())
        .unwrap_or(std::ptr::null_mut())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let data_dir = app
                .path()
                .app_data_dir()
                .map_err(|e| format!("Failed to resolve Android app_data_dir: {e}"))?;
            let engine = Agy2Engine::from_tar_gz_bytes(SEED_COMPACT_BUNDLE, data_dir)?;
            app.manage(engine);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![agy2_api])
        .run(tauri::generate_context!())
        .expect("error while running AGY2 mobile application");
}
