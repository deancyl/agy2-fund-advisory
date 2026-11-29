use agy2_core::Agy2Engine;
use serde_json::Value;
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
