mod backend;

use std::{sync::Arc, thread};

use backend::{BackendState, BackendStatus};
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager, RunEvent, State, WindowEvent,
};

const AUTOSTART_FLAG: &str = "--autostart";

struct LaunchContext {
    autostart: bool,
}

#[tauri::command]
fn backend_info(state: State<'_, Arc<BackendState>>) -> BackendStatus {
    state.status()
}

/// Re-detects the backend (spawning it if it is gone) and re-reads its token. The UI calls
/// this after repeated connection failures; poll `backend_info` for the result.
#[tauri::command]
fn refresh_backend(state: State<'_, Arc<BackendState>>) {
    let backend = Arc::clone(&state);
    thread::spawn(move || backend.start());
}

#[tauri::command]
fn launched_by_autostart(ctx: State<'_, LaunchContext>) -> bool {
    ctx.autostart
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn build_tray(app: &tauri::App) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "Show ZORO", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit ZORO", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show, &quit])?;

    let mut tray = TrayIconBuilder::with_id("zoro-tray")
        .tooltip("ZORO")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_main_window(app),
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let autostart = std::env::args().any(|arg| arg == AUTOSTART_FLAG);
    let backend = Arc::new(BackendState::default());

    let app = tauri::Builder::default()
        // Must be registered first so a second launch focuses the running instance.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            show_main_window(app);
        }))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec![AUTOSTART_FLAG]),
        ))
        .manage(Arc::clone(&backend))
        .manage(LaunchContext { autostart })
        .invoke_handler(tauri::generate_handler![
            backend_info,
            refresh_backend,
            launched_by_autostart
        ])
        .setup(move |app| {
            build_tray(app)?;
            // At sign-in the UI decides whether to reveal the window (start-minimised setting).
            if !autostart {
                show_main_window(app.handle());
            }
            let backend = Arc::clone(&backend);
            thread::spawn(move || {
                backend.start();
                backend.supervise();
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing the window keeps ZORO running in the tray; quit from the tray menu.
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("failed to build ZORO");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            app.state::<Arc<BackendState>>().stop();
        }
    });
}
