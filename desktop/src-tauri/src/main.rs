#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod sidecar;

use sidecar::SidecarManager;
use std::path::PathBuf;
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State, Url, WindowEvent};

struct AppState {
    sidecar: Arc<Mutex<SidecarManager>>,
    resource_dir: Option<PathBuf>,
}

fn push_splash_status(app: &AppHandle, msg: &str, pct: u8, err: &str) {
    if let Some(win) = app.get_webview_window("main") {
        let msg_j = serde_json::to_string(msg).unwrap_or_else(|_| "\"\"".to_string());
        let err_j = serde_json::to_string(err).unwrap_or_else(|_| "\"\"".to_string());
        let js = format!(
            "window.__AGY2_SET_STATUS__ && window.__AGY2_SET_STATUS__({}, {}, {});",
            msg_j, pct, err_j
        );
        let _ = win.eval(&js);
    }
}

fn focus_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

fn launch_sidecar_async(app: AppHandle, mgr: Arc<Mutex<SidecarManager>>, res_dir: Option<PathBuf>) {
    std::thread::spawn(move || {
        push_splash_status(&app, "正在分配本地安全端口并启动量化引擎...", 28, "");

        let start_res = {
            let mut guard = match mgr.lock() {
                Ok(g) => g,
                Err(p) => p.into_inner(),
            };
            guard.start(res_dir.as_deref())
        };

        let port = match start_res {
            Ok(p) => p,
            Err(err) => {
                push_splash_status(&app, "本地量化引擎启动失败", 100, &err);
                return;
            }
        };

        push_splash_status(
            &app,
            &format!("量化引擎正在初始化真净值湖仓 (127.0.0.1:{})...", port),
            62,
            "",
        );

        let wait_res = {
            let mut guard = match mgr.lock() {
                Ok(g) => g,
                Err(p) => p.into_inner(),
            };
            guard.wait_until_ready(Duration::from_secs(60))
        };

        match wait_res {
            Ok(()) => {
                push_splash_status(&app, "引擎已就绪，正在进入 AGY2 智投工作台...", 96, "");
                let target = format!("http://127.0.0.1:{}/", port);
                if let Ok(url) = Url::parse(&target) {
                    if let Some(win) = app.get_webview_window("main") {
                        let _ = win.navigate(url);
                    }
                }
            }
            Err(err) => {
                push_splash_status(&app, "本地量化引擎未能就绪", 100, &err);
            }
        }
    });
}

fn open_dir_in_shell(dir: &PathBuf) {
    let _ = std::fs::create_dir_all(dir);
    #[cfg(windows)]
    {
        let _ = Command::new("explorer.exe").arg(dir).spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = Command::new("open").arg(dir).spawn();
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let _ = Command::new("xdg-open").arg(dir).spawn();
    }
}

#[tauri::command]
fn retry_sidecar(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    launch_sidecar_async(app, state.sidecar.clone(), state.resource_dir.clone());
    Ok(())
}

#[tauri::command]
fn open_data_dir(state: State<'_, AppState>) -> Result<(), String> {
    let dir = {
        let guard = state.sidecar.lock().map_err(|_| "状态锁异常".to_string())?;
        guard.data_dir.clone()
    };
    open_dir_in_shell(&dir);
    Ok(())
}

fn main() {
    let sidecar_arc = Arc::new(Mutex::new(SidecarManager::new()));
    let sidecar_for_exit = sidecar_arc.clone();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            focus_main_window(app);
        }))
        .invoke_handler(tauri::generate_handler![retry_sidecar, open_data_dir])
        .setup(move |app| {
            let res_dir = app.path().resource_dir().ok();
            app.manage(AppState {
                sidecar: sidecar_arc.clone(),
                resource_dir: res_dir.clone(),
            });

            // 构建系统托盘菜单（简体中文，常驻后台零黑框）
            let open_item = MenuItem::with_id(app, "open", "打开 AGY2 智投工作台", true, None::<&str>)?;
            let restart_item = MenuItem::with_id(app, "restart", "重启本地量化引擎", true, None::<&str>)?;
            let data_item = MenuItem::with_id(app, "open_data", "打开本地数据目录", true, None::<&str>)?;
            let sep = PredefinedMenuItem::separator(app)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出 AGY2", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_item, &restart_item, &data_item, &sep, &quit_item])?;

            let mut tray_builder = TrayIconBuilder::with_id("agy2-tray")
                .menu(&menu)
                .tooltip("AGY2 智投工作台 · 本地量化引擎运行中")
                .show_menu_on_left_click(false)
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        focus_main_window(tray.app_handle());
                    }
                })
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "open" => focus_main_window(app),
                    "restart" => {
                        focus_main_window(app);
                        if let Some(st) = app.try_state::<AppState>() {
                            launch_sidecar_async(
                                app.clone(),
                                st.sidecar.clone(),
                                st.resource_dir.clone(),
                            );
                        }
                    }
                    "open_data" => {
                        if let Some(st) = app.try_state::<AppState>() {
                            if let Ok(guard) = st.sidecar.lock() {
                                open_dir_in_shell(&guard.data_dir);
                            }
                        }
                    }
                    "quit" => {
                        if let Some(st) = app.try_state::<AppState>() {
                            if let Ok(mut guard) = st.sidecar.lock() {
                                guard.stop();
                            }
                        }
                        app.exit(0);
                    }
                    _ => {}
                });

            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let _ = tray_builder.build(app)?;

            // 关闭窗口时默认隐藏到系统托盘（保持量化引擎热态，二次打开 0ms）
            if let Some(win) = app.get_webview_window("main") {
                let win_clone = win.clone();
                win.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = win_clone.hide();
                    }
                });
            }

            launch_sidecar_async(app.handle().clone(), sidecar_arc.clone(), res_dir);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building AGY2 desktop application");

    app.run(move |_app_handle, event| {
        if let RunEvent::Exit = event {
            if let Ok(mut guard) = sidecar_for_exit.lock() {
                guard.stop();
            }
        }
    });
}
