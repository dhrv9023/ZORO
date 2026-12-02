export function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export type BackendStatus =
  | { status: "starting" }
  | { status: "ready"; port: number; token: string }
  | { status: "failed"; error: string };

export async function backendStatus(): Promise<BackendStatus> {
  if (!isTauri()) {
    const token = import.meta.env.VITE_ZORO_TOKEN;
    if (!token) {
      return {
        status: "failed",
        error: "Not running inside the ZORO desktop shell and VITE_ZORO_TOKEN is not set.",
      };
    }
    return { status: "ready", port: Number(import.meta.env.VITE_ZORO_PORT ?? 8765), token };
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<BackendStatus>("backend_info");
}

/** Asks the shell to re-detect (or respawn) the backend and re-read its token. */
export async function refreshBackend(): Promise<void> {
  if (!isTauri()) return;
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("refresh_backend");
}

export async function launchedByAutostart(): Promise<boolean> {
  if (!isTauri()) return false;
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<boolean>("launched_by_autostart");
}

export async function showMainWindow(): Promise<void> {
  if (!isTauri()) return;
  const { getCurrentWindow } = await import("@tauri-apps/api/window");
  const win = getCurrentWindow();
  await win.show();
  await win.setFocus();
}

/** Returns null outside the desktop shell, where autostart cannot be managed. */
export async function getAutostart(): Promise<boolean | null> {
  if (!isTauri()) return null;
  const { isEnabled } = await import("@tauri-apps/plugin-autostart");
  return isEnabled();
}

export async function setAutostart(enabled: boolean): Promise<boolean> {
  const { enable, disable, isEnabled } = await import("@tauri-apps/plugin-autostart");
  await (enabled ? enable() : disable());
  return isEnabled();
}
