export interface Agy2AndroidNativeBridge {
  isAvailable?: () => boolean;
  getPrivacyShield?: () => boolean;
  setPrivacyShield?: (enabled: boolean) => boolean;
  getBiometricLock?: () => boolean;
  setBiometricLock?: (enabled: boolean) => boolean;
  getCutoffReminder?: () => boolean;
  setCutoffReminder?: (enabled: boolean) => boolean;
  getBriefingScheduleJson?: () => string;
  setBriefingScheduleJson?: (json: string) => boolean;
  getNotificationReadinessJson?: () => string;
  requestNotificationPermission?: () => boolean;
  openNotificationSettings?: (kind: 'notification' | 'exact_alarm' | 'battery') => boolean;
  sendNativeSystemNotification?: (title: string, body: string, slot: string) => boolean;
  consumePendingBriefingSlot?: () => string;
  shareText?: (title: string, text: string) => boolean;
  exportFile?: (filename: string, mimeType: string, content: string) => boolean;
  haptic?: (kind: 'tap' | 'confirm') => void;
}

function getBridge(): Agy2AndroidNativeBridge | null {
  if (typeof window === 'undefined') return null;
  const b = (window as unknown as { AGY2Native?: Agy2AndroidNativeBridge }).AGY2Native;
  if (!b) return null;
  try {
    return b.isAvailable ? (b.isAvailable() ? b : null) : b;
  } catch {
    return null;
  }
}

export function isAndroidNativeBridgeAvailable(): boolean {
  return getBridge() !== null;
}

export function getNativePrivacyShield(): boolean {
  try {
    return Boolean(getBridge()?.getPrivacyShield?.());
  } catch {
    return false;
  }
}

export function setNativePrivacyShield(enabled: boolean): boolean {
  try {
    return Boolean(getBridge()?.setPrivacyShield?.(enabled));
  } catch {
    return false;
  }
}

export function getNativeBiometricLock(): boolean {
  try {
    return Boolean(getBridge()?.getBiometricLock?.());
  } catch {
    return false;
  }
}

export function setNativeBiometricLock(enabled: boolean): boolean {
  try {
    return Boolean(getBridge()?.setBiometricLock?.(enabled));
  } catch {
    return false;
  }
}

export function getNativeCutoffReminder(): boolean {
  try {
    return Boolean(getBridge()?.getCutoffReminder?.());
  } catch {
    return false;
  }
}

export function setNativeCutoffReminder(enabled: boolean): boolean {
  try {
    return Boolean(getBridge()?.setCutoffReminder?.(enabled));
  } catch {
    return false;
  }
}

export interface NativeBriefingSchedule {
  enabled: boolean;
  slots: {
    pre_market: { enabled: boolean; time: string };
    midday: { enabled: boolean; time: string };
    pre_close: { enabled: boolean; time: string };
  };
}

export function getNativeBriefingSchedule(): NativeBriefingSchedule | null {
  try {
    const raw = getBridge()?.getBriefingScheduleJson?.();
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && parsed.slots) {
      return parsed as NativeBriefingSchedule;
    }
    return null;
  } catch {
    return null;
  }
}

export function setNativeBriefingSchedule(sched: NativeBriefingSchedule): boolean {
  try {
    const b = getBridge();
    if (b?.setBriefingScheduleJson) {
      return Boolean(b.setBriefingScheduleJson(JSON.stringify(sched)));
    }
    return Boolean(b?.setCutoffReminder?.(sched.enabled));
  } catch {
    return false;
  }
}

export function consumeNativePendingBriefingSlot(): string | null {
  try {
    const s = getBridge()?.consumePendingBriefingSlot?.();
    return s && s.trim() ? s.trim() : null;
  } catch {
    return null;
  }
}

export interface AndroidNotificationReadiness {
  notifications_enabled: boolean;
  post_permission_granted: boolean;
  can_schedule_exact_alarms: boolean;
  ignoring_battery_optimizations: boolean;
  scheduled_active: boolean;
  sdk_int?: number;
}

export function getNativeNotificationReadiness(): AndroidNotificationReadiness | null {
  try {
    const raw = getBridge()?.getNotificationReadinessJson?.();
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      return parsed as AndroidNotificationReadiness;
    }
    return null;
  } catch {
    return null;
  }
}

export function requestNativeNotificationPermission(): boolean {
  try {
    return Boolean(getBridge()?.requestNotificationPermission?.());
  } catch {
    return false;
  }
}

export function openNativeNotificationSettings(kind: 'notification' | 'exact_alarm' | 'battery'): boolean {
  try {
    return Boolean(getBridge()?.openNotificationSettings?.(kind));
  } catch {
    return false;
  }
}

export function sendNativeSystemNotification(title: string, body: string, slot = 'test'): boolean {
  try {
    return Boolean(getBridge()?.sendNativeSystemNotification?.(title, body, slot));
  } catch {
    return false;
  }
}

export function isAndroidTauriHost(): boolean {
  if (isAndroidNativeBridgeAvailable()) return true;
  if (typeof navigator !== 'undefined' && /Android/i.test(navigator.userAgent)) {
    const w = window as unknown as { __TAURI_INTERNALS__?: unknown; __TAURI__?: unknown };
    if (w.__TAURI_INTERNALS__ || w.__TAURI__) return true;
  }
  return false;
}

export function subscribeAndroidNativeReady(cb: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  const handler = () => cb();
  window.addEventListener('agy2-native-ready', handler);
  return () => window.removeEventListener('agy2-native-ready', handler);
}

export async function shareTextNativeOrCopy(title: string, text: string): Promise<'native' | 'web_share' | 'copied'> {
  const b = getBridge();
  if (b?.shareText) {
    b.shareText(title, text);
    return 'native';
  }
  if (typeof navigator !== 'undefined' && typeof navigator.share === 'function') {
    try {
      await navigator.share({ title, text });
      return 'web_share';
    } catch {
      // fall through to clipboard
    }
  }
  if (typeof navigator !== 'undefined' && navigator.clipboard) {
    await navigator.clipboard.writeText(text);
  }
  return 'copied';
}

export function exportJsonNativeOrWeb(filename: string, data: unknown): 'native_saf' | 'web_download' {
  const content = typeof data === 'string' ? data : JSON.stringify(data, null, 2);
  const b = getBridge();
  if (b?.exportFile) {
    b.exportFile(filename, 'application/json', content);
    return 'native_saf';
  }
  const blob = new Blob([content], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return 'web_download';
}

export function triggerNativeHaptic(kind: 'tap' | 'confirm' = 'tap'): void {
  try {
    getBridge()?.haptic?.(kind);
  } catch {
    // ignore on non-Android hosts
  }
}
