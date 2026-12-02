export interface Agy2AndroidNativeBridge {
  isAvailable?: () => boolean;
  hasOfflineOcr?: () => boolean;
  recognizeImageBase64?: (base64Data: string, reqId: string) => boolean;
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

export function exportFileNativeOrWeb(
  filename: string,
  mimeType: string,
  content: string
): 'native_saf' | 'web_download' {
  const b = getBridge();
  if (b?.exportFile) {
    b.exportFile(filename, mimeType.split(';')[0] || 'text/plain', content);
    return 'native_saf';
  }
  const blob = new Blob([content], { type: mimeType });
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

export function exportJsonNativeOrWeb(filename: string, data: unknown): 'native_saf' | 'web_download' {
  const content = typeof data === 'string' ? data : JSON.stringify(data, null, 2);
  return exportFileNativeOrWeb(filename, 'application/json;charset=utf-8', content);
}

export function triggerNativeHaptic(kind: 'tap' | 'confirm' = 'tap'): void {
  try {
    getBridge()?.haptic?.(kind);
  } catch {
    // ignore on non-Android hosts
  }
}

export function isAndroidOfflineOcrAvailable(): boolean {
  const b = getBridge();
  return Boolean(b?.recognizeImageBase64 && (b.hasOfflineOcr ? b.hasOfflineOcr() : true));
}

export function recognizeImageNativeOcr(base64DataUrl: string, timeoutMs = 30000): Promise<string> {
  return new Promise((resolve, reject) => {
    const b = getBridge();
    if (!b?.recognizeImageBase64) {
      reject(new Error('当前客户端版本未检测到离线 OCR 原生桥，请更新至最新安装包或改用「粘贴文本」导入'));
      return;
    }
    const reqId = `ocr_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const w = window as unknown as {
      __AGY2_OCR_PENDING__?: Map<string, { resolve: (s: string) => void; reject: (e: Error) => void; timer: number }>;
      __AGY2_OCR_RESULT__?: (id: string, ok: boolean, payload: string) => void;
    };
    if (!w.__AGY2_OCR_PENDING__) {
      w.__AGY2_OCR_PENDING__ = new Map();
    }
    if (!w.__AGY2_OCR_RESULT__) {
      w.__AGY2_OCR_RESULT__ = (id: string, ok: boolean, payload: string) => {
        const entry = w.__AGY2_OCR_PENDING__?.get(id);
        if (!entry) return;
        window.clearTimeout(entry.timer);
        w.__AGY2_OCR_PENDING__?.delete(id);
        if (ok) {
          entry.resolve(payload || '');
        } else {
          entry.reject(new Error(payload || '离线 OCR 识别失败'));
        }
      };
    }
    const timer = window.setTimeout(() => {
      w.__AGY2_OCR_PENDING__?.delete(reqId);
      reject(new Error('离线 OCR 识别超时，请裁剪单屏截图或改用「粘贴文本」导入'));
    }, timeoutMs);
    w.__AGY2_OCR_PENDING__.set(reqId, { resolve, reject, timer });
    try {
      const started = b.recognizeImageBase64(base64DataUrl, reqId);
      if (!started) {
        window.clearTimeout(timer);
        w.__AGY2_OCR_PENDING__.delete(reqId);
        reject(new Error('未能启动离线 OCR 引擎'));
      }
    } catch (e) {
      window.clearTimeout(timer);
      w.__AGY2_OCR_PENDING__.delete(reqId);
      reject(e instanceof Error ? e : new Error('调用离线 OCR 失败'));
    }
  });
}
