# -*- coding: utf-8 -*-
"""
Patch Tauri 2 generated Android project (`mobile/src-tauri/gen/android/`) so:
1. Security hardening in AndroidManifest.xml:
   - `android:allowBackup="false"` (prevents ADB / cloud extraction of private ledgers)
   - `android:usesCleartextTraffic="false"` (blocks plaintext HTTP MITM)
   - Permissions: INTERNET, USE_BIOMETRIC, POST_NOTIFICATIONS, RECEIVE_BOOT_COMPLETED
   - Registers non-exported `CutoffReminderReceiver` (3-slot A-share calendar-aware alarms)
     & `BootReceiver` (restores enabled alarms after device reboot)
2. Native edge-to-edge system bar insets (#0A1628 navy status bar + crisp white nav bar)
3. Native Android platform bridge (`window.AGY2Native`):
   - `FLAG_SECURE` privacy shield (**default OFF**, persisted in SharedPreferences)
   - Device screen-lock / biometric unlock on resume (**default OFF**, opt-in)
   - Native system share sheet (`Intent.ACTION_SEND`)
   - Native SAF file export (`Intent.ACTION_CREATE_DOCUMENT`)
   - 3-slot A-share calendar-aware briefing alarms (`pre_market` / `midday` / `pre_close`, **default OFF**)
     + backward-compatible `getCutoffReminder`/`setCutoffReminder`
     + notification tap `briefing_slot` forwarding into WebView (`consumePendingBriefingSlot`)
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
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

class CutoffReminderReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent?) {
    val slot = intent?.getStringExtra(EXTRA_BRIEFING_SLOT)?.takeIf { it.isNotBlank() } ?: "pre_close"
    val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    if (!MainActivity.isSlotEnabled(prefs, slot)) return

    val cal = Calendar.getInstance()
    if (isChineseTradingDay(context, cal)) {
      val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val ch = NotificationChannel(
          CHANNEL_ID,
          "AGY2 交易日三时段简报提醒",
          NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
          description = "A股交易日盘前、午休与尾盘操作定调提醒（法定休市日自动静默）"
        }
        nm.createNotificationChannel(ch)
      }

      val (notifId, title, body) = when (slot) {
        "pre_market" -> Triple(
          1401,
          "AGY2 盘前简报 · 隔夜影响已就绪",
          "点击打开查看昨夜外盘/宏观与持仓相关要闻摘要（已默认脱敏保护隐私）。"
        )
        "midday" -> Triple(
          1402,
          "AGY2 午休复盘 · 半日走势与预期核对",
          "点击打开查看上午持仓估算、涨跌归因以及与盘前预期的偏差核对。"
        )
        else -> Triple(
          1403,
          "AGY2 尾盘定调 · 15:00 前操作建议",
          "距基金申赎截止不足 30 分钟，点击打开核对今日必达操作建议或按兵不动确认。"
        )
      }

      val openIntent = Intent(context, MainActivity::class.java).apply {
        flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
        putExtra(EXTRA_BRIEFING_SLOT, slot)
      }
      val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0
      val openPi = PendingIntent.getActivity(context, notifId, openIntent, piFlags)

      val notif = NotificationCompat.Builder(context, CHANNEL_ID)
        .setSmallIcon(android.R.drawable.ic_dialog_info)
        .setContentTitle(title)
        .setContentText(body)
        .setStyle(NotificationCompat.BigTextStyle().bigText(body))
        .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        .setAutoCancel(true)
        .setContentIntent(openPi)
        .build()
      nm.notify(notifId, notif)
    }

    // Re-schedule next trading-day alarm cleanly for this slot
    MainActivity.scheduleSlotAlarm(context, slot)
  }

  companion object {
    const val PREFS_NAME = "agy2_native_prefs"
    const val KEY_CUTOFF_REMINDER = "cutoff_reminder_enabled"
    const val KEY_BRIEFING_SCHEDULE = "briefing_schedule_json"
    const val EXTRA_BRIEFING_SLOT = "briefing_slot"
    const val CHANNEL_ID = "agy2_daily_briefing"

    fun isChineseTradingDay(context: Context, cal: Calendar): Boolean {
      val dow = cal.get(Calendar.DAY_OF_WEEK)
      if (dow == Calendar.SATURDAY || dow == Calendar.SUNDAY) return false
      val fmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)
      val ymd = fmt.format(cal.time)
      val calFile = File(context.filesDir, "briefings/trade_calendar.json")
      if (calFile.isFile) {
        try {
          val obj = JSONObject(calFile.readText(Charsets.UTF_8))
          val days = obj.optJSONArray("trade_days")
          if (days != null && days.length() > 0) {
            val minD = days.optString(0, "")
            val maxD = days.optString(days.length() - 1, "")
            if (ymd >= minD && ymd <= maxD) {
              for (i in 0 until days.length()) {
                if (days.optString(i) == ymd) return true
              }
              return false
            }
          }
          val holidays = obj.optJSONArray("builtin_holidays")
          if (holidays != null) {
            for (i in 0 until holidays.length()) {
              if (holidays.optString(i) == ymd) return false
            }
          }
        } catch (_: Exception) {
          // fallback to weekday check
        }
      }
      return true
    }
  }
}
"""

BOOT_RECEIVER_KT = """package com.agy2.fundadvisory

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class BootReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent?) {
    val action = intent?.action ?: return
    if (action == Intent.ACTION_BOOT_COMPLETED || action == Intent.ACTION_MY_PACKAGE_REPLACED) {
      MainActivity.rescheduleAllBriefingAlarms(context)
    }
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
import android.content.SharedPreferences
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
import org.json.JSONObject
import java.util.Calendar

class MainActivity : TauriActivity() {
  private var lastBackPressMs: Long = 0L
  private var lastPausedMs: Long = 0L
  private var awaitingUnlock: Boolean = false
  private var bridgeAttached: Boolean = false
  private var pendingExportContent: String? = null
  private var pendingBriefingSlot: String? = null
  private var pendingScheduleAfterPerm: String? = null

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
    val schedJson = pendingScheduleAfterPerm
    pendingScheduleAfterPerm = null
    if (granted) {
      if (!schedJson.isNullOrBlank()) {
        prefs().edit()
          .putString(CutoffReminderReceiver.KEY_BRIEFING_SCHEDULE, schedJson)
          .putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, true)
          .apply()
      } else {
        prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, true).apply()
      }
      rescheduleAllBriefingAlarms(this)
      Toast.makeText(this, "已开启交易日三时段简报提醒（休市日自动静默）", Toast.LENGTH_SHORT).show()
    } else {
      prefs().edit().putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false).apply()
      Toast.makeText(this, "未授予通知权限，无法推送定时简报提醒", Toast.LENGTH_SHORT).show()
    }
  }

  private fun prefs(): SharedPreferences =
    getSharedPreferences(CutoffReminderReceiver.PREFS_NAME, Context.MODE_PRIVATE)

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

  private fun dispatchPendingSlotToWebView(root: View) {
    val slot = pendingBriefingSlot ?: return
    val wv = findFirstWebView(root) ?: return
    val safeSlot = slot.replace("'", "")
    wv.evaluateJavascript(
      "(function(){ window.__AGY2_PENDING_BRIEFING_SLOT__ = '$safeSlot'; if (window.__AGY2_OPEN_BRIEFING__) { window.__AGY2_OPEN_BRIEFING__('$safeSlot'); } })();",
      null
    )
  }

  private fun attachNativeBridgeWithRetry(root: View, attempt: Int = 0) {
    if (bridgeAttached || attempt > 20) {
      if (bridgeAttached) dispatchPendingSlotToWebView(root)
      return
    }
    val wv = findFirstWebView(root)
    if (wv != null) {
      wv.addJavascriptInterface(Agy2NativeBridge(), "AGY2Native")
      bridgeAttached = true
      dispatchPendingSlotToWebView(root)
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

  private fun captureBriefingSlotFromIntent(intent: Intent?) {
    val s = intent?.getStringExtra(CutoffReminderReceiver.EXTRA_BRIEFING_SLOT)
    if (!s.isNullOrBlank()) {
      pendingBriefingSlot = s
    }
  }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    captureBriefingSlotFromIntent(intent)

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

  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    setIntent(intent)
    captureBriefingSlotFromIntent(intent)
    val contentRoot = findViewById<View>(android.R.id.content)
    dispatchPendingSlotToWebView(contentRoot)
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
        cancelAllBriefingAlarms(this@MainActivity)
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
      rescheduleAllBriefingAlarms(this@MainActivity)
      return true
    }

    @JavascriptInterface
    fun getBriefingScheduleJson(): String {
      return prefs().getString(CutoffReminderReceiver.KEY_BRIEFING_SCHEDULE, null)
        ?: defaultScheduleJson(prefs().getBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false))
    }

    @JavascriptInterface
    fun setBriefingScheduleJson(jsonStr: String): Boolean {
      val parsed = try { JSONObject(jsonStr) } catch (_: Exception) { return false }
      val masterEnabled = parsed.optBoolean("enabled", false)
      if (masterEnabled && Build.VERSION.SDK_INT >= 33) {
        val perm = ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS)
        if (perm != PackageManager.PERMISSION_GRANTED) {
          pendingScheduleAfterPerm = jsonStr
          runOnUiThread { notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS) }
          return false
        }
      }
      prefs().edit()
        .putString(CutoffReminderReceiver.KEY_BRIEFING_SCHEDULE, jsonStr)
        .putBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, masterEnabled)
        .apply()
      if (masterEnabled) {
        rescheduleAllBriefingAlarms(this@MainActivity)
      } else {
        cancelAllBriefingAlarms(this@MainActivity)
      }
      return masterEnabled
    }

    @JavascriptInterface
    fun consumePendingBriefingSlot(): String {
      val s = pendingBriefingSlot ?: ""
      pendingBriefingSlot = null
      return s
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

    private val SLOT_SPECS = listOf(
      Triple("pre_market", 1401, "08:45"),
      Triple("midday", 1402, "11:35"),
      Triple("pre_close", 1403, "14:30")
    )

    fun defaultScheduleJson(enabled: Boolean): String {
      return JSONObject().apply {
        put("enabled", enabled)
        put("slots", JSONObject().apply {
          put("pre_market", JSONObject().apply { put("enabled", true); put("time", "08:45") })
          put("midday", JSONObject().apply { put("enabled", true); put("time", "11:35") })
          put("pre_close", JSONObject().apply { put("enabled", true); put("time", "14:30") })
        })
      }.toString()
    }

    fun isSlotEnabled(prefs: SharedPreferences, slot: String): Boolean {
      val raw = prefs.getString(CutoffReminderReceiver.KEY_BRIEFING_SCHEDULE, null)
      if (!raw.isNullOrBlank()) {
        try {
          val obj = JSONObject(raw)
          if (!obj.optBoolean("enabled", false)) return false
          val slots = obj.optJSONObject("slots") ?: return slot == "pre_close"
          val sc = slots.optJSONObject(slot) ?: return false
          return sc.optBoolean("enabled", false)
        } catch (_: Exception) {
          // fallback below
        }
      }
      return slot == "pre_close" && prefs.getBoolean(CutoffReminderReceiver.KEY_CUTOFF_REMINDER, false)
    }

    private fun slotTime(prefs: SharedPreferences, slot: String, fallback: String): Pair<Int, Int> {
      var hhmm = fallback
      val raw = prefs.getString(CutoffReminderReceiver.KEY_BRIEFING_SCHEDULE, null)
      if (!raw.isNullOrBlank()) {
        try {
          val t = JSONObject(raw).optJSONObject("slots")?.optJSONObject(slot)?.optString("time", fallback)
          if (!t.isNullOrBlank() && t.length == 5 && t[2] == ':') hhmm = t
        } catch (_: Exception) {}
      }
      val hh = hhmm.substring(0, 2).toIntOrNull()?.coerceIn(0, 23) ?: 14
      val mm = hhmm.substring(3, 5).toIntOrNull()?.coerceIn(0, 59) ?: 30
      return Pair(hh, mm)
    }

    private fun slotPendingIntent(context: Context, slot: String, reqCode: Int): PendingIntent {
      val intent = Intent(context, CutoffReminderReceiver::class.java).apply {
        putExtra(CutoffReminderReceiver.EXTRA_BRIEFING_SLOT, slot)
      }
      val flags = PendingIntent.FLAG_UPDATE_CURRENT or
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0
      return PendingIntent.getBroadcast(context, reqCode, intent, flags)
    }

    fun scheduleSlotAlarm(context: Context, slot: String) {
      val spec = SLOT_SPECS.firstOrNull { it.first == slot } ?: return
      val prefs = context.getSharedPreferences(CutoffReminderReceiver.PREFS_NAME, Context.MODE_PRIVATE)
      val am = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
      val pi = slotPendingIntent(context, spec.first, spec.second)
      if (!isSlotEnabled(prefs, slot)) {
        am.cancel(pi)
        return
      }
      val (hh, mm) = slotTime(prefs, slot, spec.third)
      val cal = Calendar.getInstance().apply {
        set(Calendar.HOUR_OF_DAY, hh)
        set(Calendar.MINUTE, mm)
        set(Calendar.SECOND, 0)
        set(Calendar.MILLISECOND, 0)
        if (timeInMillis <= System.currentTimeMillis()) {
          add(Calendar.DAY_OF_YEAR, 1)
        }
        var guard = 0
        while (!CutoffReminderReceiver.isChineseTradingDay(context, this) && guard < 20) {
          add(Calendar.DAY_OF_YEAR, 1)
          guard++
        }
      }
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
        am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, cal.timeInMillis, pi)
      } else {
        am.set(AlarmManager.RTC_WAKEUP, cal.timeInMillis, pi)
      }
    }

    fun rescheduleAllBriefingAlarms(context: Context) {
      for ((slot, _, _) in SLOT_SPECS) {
        scheduleSlotAlarm(context, slot)
      }
    }

    fun cancelAllBriefingAlarms(context: Context) {
      val am = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
      for ((slot, reqCode, _) in SLOT_SPECS) {
        am.cancel(slotPendingIntent(context, slot, reqCode))
      }
    }

    fun scheduleNextCutoffAlarm(context: Context) = rescheduleAllBriefingAlarms(context)
    fun cancelCutoffAlarm(context: Context) = cancelAllBriefingAlarms(context)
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
        (kt_path.parent / "CutoffReminderReceiver.kt").write_text(CUTOFF_RECEIVER_KT, encoding="utf-8")
        (kt_path.parent / "BootReceiver.kt").write_text(BOOT_RECEIVER_KT, encoding="utf-8")
        print(f"[OK] Patched MainActivity.kt, CutoffReminderReceiver.kt & BootReceiver.kt in {kt_path.parent}")

    manifest_path = android_gen_dir / "app" / "src" / "main" / "AndroidManifest.xml"
    if manifest_path.is_file():
        manifest = manifest_path.read_text(encoding="utf-8")
        perms = [
            "android.permission.INTERNET",
            "android.permission.USE_BIOMETRIC",
            "android.permission.POST_NOTIFICATIONS",
            "android.permission.RECEIVE_BOOT_COMPLETED",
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

        if "CutoffReminderReceiver" not in manifest:
            manifest = manifest.replace(
                "</application>",
                '        <receiver android:name=".CutoffReminderReceiver" android:exported="false" />\n    </application>',
                1,
            )
        if "BootReceiver" not in manifest:
            boot_xml = (
                '        <receiver android:name=".BootReceiver" android:exported="false">\n'
                '            <intent-filter>\n'
                '                <action android:name="android.intent.action.BOOT_COMPLETED" />\n'
                '                <action android:name="android.intent.action.MY_PACKAGE_REPLACED" />\n'
                '            </intent-filter>\n'
                '        </receiver>\n    </application>'
            )
            manifest = manifest.replace("</application>", boot_xml, 1)

        manifest_path.write_text(manifest, encoding="utf-8")
        print("[OK] Hardened AndroidManifest.xml (allowBackup=false, usesCleartextTraffic=false, permissions & 3-slot receivers)")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    gen_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "mobile" / "src-tauri" / "gen" / "android"
    patch_android_project(gen_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
