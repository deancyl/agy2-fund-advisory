# -*- coding: utf-8 -*-
"""
Patch Tauri 2 generated Android project (`mobile/src-tauri/gen/android/`) so:
1. Security hardening in AndroidManifest.xml:
   - `android:allowBackup="false"` (prevents ADB / cloud extraction of private ledgers)
   - `android:usesCleartextTraffic="false"` (blocks plaintext HTTP MITM)
   - Permissions: INTERNET, USE_BIOMETRIC, POST_NOTIFICATIONS
   - Registers non-exported `CutoffReminderReceiver` for weekday 14:25 local alerts
2. Native edge-to-edge system bar insets (#0A1628 navy status bar + crisp white nav bar)
3. Native Android platform bridge (`window.AGY2Native`):
   - `FLAG_SECURE` privacy shield (**default OFF**, persisted in SharedPreferences)
   - Device screen-lock / biometric unlock on resume (**default OFF**, opt-in)
   - Native system share sheet (`Intent.ACTION_SEND`)
   - Native SAF file export (`Intent.ACTION_CREATE_DOCUMENT`)
   - Weekday 14:25 local cutoff reminder (`AlarmManager` + `NotificationCompat`, **default OFF**)
   - Native haptic feedback (`HapticFeedbackConstants`)
   - Native back-gesture handling (`OnBackPressedCallback` + double-tap exit Toast)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CUTOFF_RECEIVER_KT = """package com.agy2.fundadvisory

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import java.util.Calendar

class CutoffReminderReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent?) {
    val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    if (!prefs.getBoolean(KEY_CUTOFF_REMINDER, false)) return

    val cal = Calendar.getInstance()
    val dow = cal.get(Calendar.DAY_OF_WEEK)
    val isWeekday = dow != Calendar.SATURDAY && dow != Calendar.SUNDAY

    if (isWeekday) {
      val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val ch = NotificationChannel(
          CHANNEL_ID,
          "14:25 尾盘决策提醒",
          NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
          description = "交易日 14:25 提醒查看基金估值与调仓清单"
        }
        nm.createNotificationChannel(ch)
      }

      val openIntent = Intent(context, MainActivity::class.java).apply {
        flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
      }
      val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0
      val openPi = PendingIntent.getActivity(context, 1425, openIntent, piFlags)

      val notif = NotificationCompat.Builder(context, CHANNEL_ID)
        .setSmallIcon(android.R.drawable.ic_dialog_info)
        .setContentTitle("AGY2 智投 · 14:30 尾盘决策窗口")
        .setContentText("距基金申赎截止还有 35 分钟，点击核对当日估值偏差与调仓清单。")
        .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        .setAutoCancel(true)
        .setContentIntent(openPi)
        .build()
      nm.notify(1425, notif)
    }

    // Re-schedule next weekday 14:25 cleanly
    MainActivity.scheduleNextCutoffAlarm(context)
  }

  companion object {
    const val PREFS_NAME = "agy2_native_prefs"
    const val KEY_CUTOFF_REMINDER = "cutoff_reminder_enabled"
    const val CHANNEL_ID = "agy2_cutoff_reminder"
  }
}
"""

MAIN_ACTIVITY_KT = """package com.agy2.fundadvisory

import android.Manifest
import android.app.Activity
import android.app.AlarmManager
import android.app.KeyguardManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.HapticFeedbackConstants
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.util.Calendar

class MainActivity : TauriActivity() {
  private var lastBackPressMs: Long = 0L
  private var lastPausedMs: Long = 0L
  private var awaitingUnlock: Boolean = false
  private var bridgeAttached: Boolean = false
  private var pendingExportContent: String? = null

  private val exportDocLauncher = registerForActivityResult(
    ActivityResultContracts.StartActivityForResult()
  ) { res ->
    val uri: Uri? = if (res.resultCode == Activity.RESULT_OK) res.data?.data else null
    val body = pendingExportContent
    pendingExportContent = null
    if (uri != null && body != null) {
      try {
        contentResolver.openOutputStream(uri)?.use { out ->
          out.write(body.toByteArray(Charsets.UTF_8))
          out.flush()
        }
        Toast.makeText(this, "备份文件已安全保存", Toast.LENGTH_SHORT).show()
      } catch (e: Exception) {
        Toast.makeText(this, "导出失败：${e.message}", Toast.LENGTH_LONG).show()
      }
    }
  }

  private val deviceUnlockLauncher = registerForActivityResult(
    ActivityResultContracts.StartActivityForResult()
  ) { res ->
    awaitingUnlock = false
    if (res.resultCode != Activity.RESULT_OK) {
      Toast.makeText(this, "未完成身份验证，已退出应用以保护本地账本", Toast.LENGTH_SHORT).show()
      finish()
    }
  }

  private val notifPermLauncher = registerForActivityResult(
    ActivityResultContracts.RequestPermission()
  ) { granted ->
    if (granted) {
      prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, true).apply()
      scheduleNextCutoffAlarm(this)
      Toast.makeText(this, "已开启工作日 14:25 尾盘决策提醒", Toast.LENGTH_SHORT).show()
    } else {
      prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false).apply()
      Toast.makeText(this, "未授予通知权限，无法推送 14:25 提醒", Toast.LENGTH_SHORT).show()
    }
  }

  private fun prefs() = getSharedPreferences(CutoffReminderReceiver.PREFS_NAME, Context.MODE_PRIVATE)

  private fun applyPrivacyShield(enabled: Boolean) {
    if (enabled) {
      window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
    } else {
      window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE)
    }
  }

  private fun findFirstWebView(root: View?): WebView? {
    if (root == null) return null
    if (root is WebView) return root
    if (root is ViewGroup) {
      for (i in 0 until root.childCount) {
        val hit = findFirstWebView(root.getChildAt(i))
        if (hit != null) return hit
      }
    }
    return null
  }

  private fun attachNativeBridgeWithRetry(root: View, attempt: Int = 0) {
    if (bridgeAttached || attempt > 20) return
    val wv = findFirstWebView(root)
    if (wv != null) {
      wv.addJavascriptInterface(Agy2NativeBridge(), "AGY2Native")
      bridgeAttached = true
    } else {
      root.postDelayed({ attachNativeBridgeWithRetry(root, attempt + 1) }, 150L)
    }
  }

  private fun handleDoubleTapExit() {
    val now = System.currentTimeMillis()
    if (now - lastBackPressMs < 2000L) {
      finish()
    } else {
      lastBackPressMs = now
      Toast.makeText(this, "再按一次退出 AGY2 智投", Toast.LENGTH_SHORT).show()
    }
  }

  private fun triggerDeviceLockIfNeeded(force: Boolean) {
    if (awaitingUnlock) return
    if (!prefs().getBoolean(KEY_BIOMETRIC_LOCK, false)) return
    val now = System.currentTimeMillis()
    if (!force && lastPausedMs > 0L && (now - lastPausedMs) < 180_000L) return
    val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager ?: return
    if (!km.isDeviceSecure) return
    @Suppress("DEPRECATION")
    val intent = km.createConfirmDeviceCredentialIntent(
      "AGY2 智投 · 本地账本验证",
      "请使用指纹、面容或锁屏密码解锁私有持仓数据"
    )
    if (intent != null) {
      awaitingUnlock = true
      deviceUnlockLauncher.launch(intent)
    }
  }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)

    // FLAG_SECURE privacy shield strictly defaults to OFF (false) unless user enables it
    applyPrivacyShield(prefs().getBoolean(KEY_PRIVACY_SHIELD, false))

    WindowCompat.setDecorFitsSystemWindows(window, false)
    @Suppress("DEPRECATION")
    window.statusBarColor = Color.parseColor("#0A1628")
    @Suppress("DEPRECATION")
    window.navigationBarColor = Color.WHITE

    val controller = WindowInsetsControllerCompat(window, window.decorView)
    controller.isAppearanceLightStatusBars = false
    controller.isAppearanceLightNavigationBars = true

    val contentRoot = findViewById<View>(android.R.id.content)
    contentRoot.setBackgroundColor(Color.parseColor("#0A1628"))
    ViewCompat.setOnApplyWindowInsetsListener(contentRoot) { view, windowInsets ->
      val bars = windowInsets.getInsets(
        WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout()
      )
      view.setPadding(bars.left, bars.top, bars.right, 0)
      WindowInsetsCompat.Builder(windowInsets)
        .setInsets(WindowInsetsCompat.Type.systemBars(), Insets.of(0, 0, 0, bars.bottom))
        .setInsets(WindowInsetsCompat.Type.displayCutout(), Insets.NONE)
        .build()
    }
    ViewCompat.requestApplyInsets(contentRoot)

    attachNativeBridgeWithRetry(contentRoot)

    onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
      override fun handleOnBackPressed() {
        val wv = findFirstWebView(contentRoot)
        if (wv != null) {
          wv.evaluateJavascript(
            "(function(){ return window.__AGY2_HANDLE_BACK__ ? Boolean(window.__AGY2_HANDLE_BACK__()) : false; })()"
          ) { result ->
            if (result != "true") {
              runOnUiThread { handleDoubleTapExit() }
            }
          }
        } else {
          handleDoubleTapExit()
        }
      }
    })

    triggerDeviceLockIfNeeded(force = true)
  }

  override fun onPause() {
    super.onPause()
    lastPausedMs = System.currentTimeMillis()
  }

  override fun onResume() {
    super.onResume()
    val contentRoot = findViewById<View>(android.R.id.content)
    attachNativeBridgeWithRetry(contentRoot)
    if (lastPausedMs > 0L) {
      triggerDeviceLockIfNeeded(force = false)
    }
  }

  inner class Agy2NativeBridge {
    @JavascriptInterface
    fun isAvailable(): Boolean = true

    @JavascriptInterface
    fun getPrivacyShield(): Boolean = prefs().getBoolean(KEY_PRIVACY_SHIELD, false)

    @JavascriptInterface
    fun setPrivacyShield(enabled: Boolean): Boolean {
      prefs().edit().putBoolean(KEY_PRIVACY_SHIELD, enabled).apply()
      runOnUiThread { applyPrivacyShield(enabled) }
      return enabled
    }

    @JavascriptInterface
    fun getBiometricLock(): Boolean = prefs().getBoolean(KEY_BIOMETRIC_LOCK, false)

    @JavascriptInterface
    fun setBiometricLock(enabled: Boolean): Boolean {
      val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
      if (enabled && (km == null || !km.isDeviceSecure)) {
        runOnUiThread {
          Toast.makeText(this@MainActivity, "请先在手机系统设置中开启锁屏密码或指纹", Toast.LENGTH_LONG).show()
        }
        return false
      }
      prefs().edit().putBoolean(KEY_BIOMETRIC_LOCK, enabled).apply()
      return enabled
    }

    @JavascriptInterface
    fun getCutoffReminder(): Boolean = prefs().getBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false)

    @JavascriptInterface
    fun setCutoffReminder(enabled: Boolean): Boolean {
      if (!enabled) {
        prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false).apply()
        cancelCutoffAlarm(this@MainActivity)
        return false
      }
      if (Build.VERSION.SDK_INT >= 33) {
        val perm = ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS)
        if (perm != PackageManager.PERMISSION_GRANTED) {
          runOnUiThread { notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS) }
          return false
        }
      }
      prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, true).apply()
      scheduleNextCutoffAlarm(this@MainActivity)
      return true
    }

    @JavascriptInterface
    fun shareText(title: String, text: String): Boolean {
      runOnUiThread {
        val sendIntent = Intent(Intent.ACTION_SEND).apply {
          type = "text/plain"
          putExtra(Intent.EXTRA_SUBJECT, title)
          putExtra(Intent.EXTRA_TEXT, text)
        }
        startActivity(Intent.createChooser(sendIntent, title.ifBlank { "分享调仓参考清单" }))
      }
      return true
    }

    @JavascriptInterface
    fun exportFile(filename: String, mimeType: String, content: String): Boolean {
      pendingExportContent = content
      runOnUiThread {
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
          addCategory(Intent.CATEGORY_OPENABLE)
          type = mimeType.ifBlank { "application/json" }
          putExtra(Intent.EXTRA_TITLE, filename.ifBlank { "agy2_backup.json" })
        }
        exportDocLauncher.launch(intent)
      }
      return true
    }

    @JavascriptInterface
    fun haptic(kind: String) {
      runOnUiThread {
        val root = findViewById<View>(android.R.id.content)
        val code = when (kind) {
          "confirm" -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            HapticFeedbackConstants.CONFIRM
          } else {
            HapticFeedbackConstants.VIRTUAL_KEY
          }
          else -> HapticFeedbackConstants.KEYBOARD_TAP
        }
        root?.performHapticFeedback(code)
      }
    }
  }

  companion object {
    const val KEY_PRIVACY_SHIELD = "privacy_shield_enabled"
    const val KEY_BIOMETRIC_LOCK = "biometric_lock_enabled"

    private fun alarmPendingIntent(context: Context): PendingIntent {
      val intent = Intent(context, CutoffReminderReceiver::class.java)
      val flags = PendingIntent.FLAG_UPDATE_CURRENT or
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0
      return PendingIntent.getBroadcast(context, 1425, intent, flags)
    }

    fun scheduleNextCutoffAlarm(context: Context) {
      val am = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
      val cal = Calendar.getInstance().apply {
        set(Calendar.HOUR_OF_DAY, 14)
        set(Calendar.MINUTE, 25)
        set(Calendar.SECOND, 0)
        set(Calendar.MILLISECOND, 0)
        if (timeInMillis <= System.currentTimeMillis()) {
          add(Calendar.DAY_OF_YEAR, 1)
        }
        while (get(Calendar.DAY_OF_WEEK) == Calendar.SATURDAY || get(Calendar.DAY_OF_WEEK) == Calendar.SUNDAY) {
          add(Calendar.DAY_OF_YEAR, 1)
        }
      }
      val pi = alarmPendingIntent(context)
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
        am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, cal.timeInMillis, pi)
      } else {
        am.set(AlarmManager.RTC_WAKEUP, cal.timeInMillis, pi)
      }
    }

    fun cancelCutoffAlarm(context: Context) {
      val am = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
      am.cancel(alarmPendingIntent(context))
    }
  }
}
"""


def _ensure_manifest_attr(app_open_tag: str, attr: str, value: str) -> str:
    pat = re.compile(rf'{re.escape(attr)}="[^"]*"')
    if pat.search(app_open_tag):
        return pat.sub(f'{attr}="{value}"', app_open_tag)
    return app_open_tag.rstrip(">") + f' {attr}="{value}">'


def patch_android_project(android_gen_dir: Path) -> None:
    if not android_gen_dir.is_dir():
        raise FileNotFoundError(f"Generated Android project not found: {android_gen_dir}")

    java_root = android_gen_dir / "app" / "src" / "main" / "java"
    matches = list(java_root.rglob("MainActivity.kt"))
    if not matches:
        raise FileNotFoundError(f"MainActivity.kt not found under {java_root}")

    for kt_path in matches:
        kt_path.write_text(MAIN_ACTIVITY_KT, encoding="utf-8")
        receiver_path = kt_path.parent / "CutoffReminderReceiver.kt"
        receiver_path.write_text(CUTOFF_RECEIVER_KT, encoding="utf-8")
        print(f"[OK] Patched MainActivity.kt & CutoffReminderReceiver.kt in {kt_path.parent}")

    manifest_path = android_gen_dir / "app" / "src" / "main" / "AndroidManifest.xml"
    if manifest_path.is_file():
        manifest = manifest_path.read_text(encoding="utf-8")
        perms = [
            "android.permission.INTERNET",
            "android.permission.USE_BIOMETRIC",
            "android.permission.POST_NOTIFICATIONS",
        ]
        for perm in perms:
            if perm not in manifest:
                manifest = manifest.replace(
                    "<application",
                    f'    <uses-permission android:name="{perm}" />\n    <application',
                    1,
                )

        # Enforce allowBackup="false" and usesCleartextTraffic="false" on <application ...>
        m_app = re.search(r"<application\b[^>]*>", manifest, flags=re.DOTALL)
        if m_app:
            orig_tag = m_app.group(0)
            new_tag = _ensure_manifest_attr(orig_tag, "android:allowBackup", "false")
            new_tag = _ensure_manifest_attr(new_tag, "android:usesCleartextTraffic", "false")
            manifest = manifest.replace(orig_tag, new_tag, 1)

        # Register non-exported CutoffReminderReceiver
        if "CutoffReminderReceiver" not in manifest:
            manifest = manifest.replace(
                "</application>",
                '        <receiver android:name=".CutoffReminderReceiver" android:exported="false" />\n    </application>',
                1,
            )
        manifest_path.write_text(manifest, encoding="utf-8")
        print(f"[OK] Hardened AndroidManifest.xml (allowBackup=false, usesCleartextTraffic=false, permissions & receiver)")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    gen_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "mobile" / "src-tauri" / "gen" / "android"
    patch_android_project(gen_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
