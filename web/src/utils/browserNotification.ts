import { isAndroidNativeBridgeAvailable } from './androidNative';

const WEB_NOTIFIED_PREFIX = 'agy2_web_notified:';
const WEB_NOTIF_LOCAL_PREF_KEY = 'agy2_web_browser_notif_enabled';

export function isTauriDesktopShell(): boolean {
  if (typeof document === 'undefined') return false;
  const meta = document.querySelector('meta[name="agy2-desktop-shell"]');
  return meta?.getAttribute('content') === '1';
}

export function getNotificationHostEnvironment(): 'desktop' | 'android' | 'web' {
  if (isAndroidNativeBridgeAvailable()) return 'android';
  if (isTauriDesktopShell()) return 'desktop';
  return 'web';
}

export function isBrowserNotificationSupported(): boolean {
  if (typeof window === 'undefined') return false;
  if (getNotificationHostEnvironment() !== 'web') return false;
  if (!('Notification' in window)) return false;
  return Boolean(window.isSecureContext);
}

export function getBrowserNotificationPermission(): NotificationPermission | 'unsupported' {
  if (!isBrowserNotificationSupported()) return 'unsupported';
  return window.Notification.permission;
}

export function getLocalWebNotifOptIn(): boolean {
  try {
    return window.localStorage.getItem(WEB_NOTIF_LOCAL_PREF_KEY) === '1';
  } catch {
    return false;
  }
}

export function setLocalWebNotifOptIn(enabled: boolean): void {
  try {
    window.localStorage.setItem(WEB_NOTIF_LOCAL_PREF_KEY, enabled ? '1' : '0');
  } catch {
    // ignore storage errors
  }
}

export async function requestBrowserNotificationPermission(): Promise<NotificationPermission | 'unsupported'> {
  if (!isBrowserNotificationSupported()) return 'unsupported';
  try {
    const res = await window.Notification.requestPermission();
    if (res === 'granted') {
      setLocalWebNotifOptIn(true);
    }
    return res;
  } catch {
    return 'denied';
  }
}

function claimNotificationLock(briefingId: string): boolean {
  if (briefingId.startsWith('test:')) return true;
  try {
    const key = `${WEB_NOTIFIED_PREFIX}${briefingId}`;
    if (window.localStorage.getItem(key)) return false;
    window.localStorage.setItem(key, String(Date.now()));
    return true;
  } catch {
    return true;
  }
}

export function showBrowserNotification(params: {
  briefingId: string;
  title: string;
  body: string;
  onClick?: () => void;
}): boolean {
  if (!isBrowserNotificationSupported()) return false;
  if (window.Notification.permission !== 'granted') return false;
  if (!claimNotificationLock(params.briefingId)) return false;

  try {
    const notif = new window.Notification(params.title, {
      body: params.body,
      tag: params.briefingId,
      silent: false,
    });
    notif.onclick = () => {
      try {
        window.focus();
      } catch {
        // ignore
      }
      notif.close();
      params.onClick?.();
    };
    return true;
  } catch {
    return false;
  }
}
