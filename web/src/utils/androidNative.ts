export interface Agy2AndroidNativeBridge {
  isAvailable?: () => boolean;
  getPrivacyShield?: () => boolean;
  setPrivacyShield?: (enabled: boolean) => boolean;
  getBiometricLock?: () => boolean;
  setBiometricLock?: (enabled: boolean) => boolean;
  getCutoffReminder?: () => boolean;
  setCutoffReminder?: (enabled: boolean) => boolean;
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
