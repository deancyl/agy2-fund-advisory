# -*- coding: utf-8 -*-
"""
Patch Tauri 2 generated Android project (`mobile/src-tauri/gen/android/`) so:
1. Status bar never overlaps the app TopBar on Android 7..16 (including Android 15/16
   forced edge-to-edge & camera display cutouts), using solid #0A1628 navy top inset
   with crisp light (white) status bar icons.
2. Bottom navigation bar stays pure white with dark gesture pill, preserving bottom
   safe-area insets for WebView's `.safe-bottom-bar`.
3. `android.permission.INTERNET` is guaranteed present for optional live index quotes.
"""

from __future__ import annotations

import sys
from pathlib import Path

MAIN_ACTIVITY_KT = """package com.agy2.fundadvisory

import android.graphics.Color
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.webkit.WebView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

class MainActivity : TauriActivity() {
  private var lastBackPressMs: Long = 0L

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

  private fun handleDoubleTapExit() {
    val now = System.currentTimeMillis()
    if (now - lastBackPressMs < 2000L) {
      finish()
    } else {
      lastBackPressMs = now
      Toast.makeText(this, "再按一次退出 AGY2 智投", Toast.LENGTH_SHORT).show()
    }
  }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)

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
      // Consume top/left/right natively with #0A1628 navy background so status bar never
      // collides with TopBar, while forwarding bottom inset to WebView's white bottom nav.
      view.setPadding(bars.left, bars.top, bars.right, 0)
      WindowInsetsCompat.Builder(windowInsets)
        .setInsets(WindowInsetsCompat.Type.systemBars(), Insets.of(0, 0, 0, bars.bottom))
        .setInsets(WindowInsetsCompat.Type.displayCutout(), Insets.NONE)
        .build()
    }
    ViewCompat.requestApplyInsets(contentRoot)

    // Native Android back gesture/button handling:
    // 1. Let the React shell close open modals/drawers or return to the default tab first.
    // 2. On the root screen, require double-tap within 2s with a native Toast instead of instant exit.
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
  }
}
"""


def patch_android_project(android_gen_dir: Path) -> None:
    if not android_gen_dir.is_dir():
        raise FileNotFoundError(f"Generated Android project not found: {android_gen_dir}")

    java_root = android_gen_dir / "app" / "src" / "main" / "java"
    matches = list(java_root.rglob("MainActivity.kt"))
    if not matches:
        raise FileNotFoundError(f"MainActivity.kt not found under {java_root}")

    for kt_path in matches:
        kt_path.write_text(MAIN_ACTIVITY_KT, encoding="utf-8")
        print(f"[OK] Patched edge-to-edge safe-area insets in {kt_path}")

    manifest_path = android_gen_dir / "app" / "src" / "main" / "AndroidManifest.xml"
    if manifest_path.is_file():
        manifest = manifest_path.read_text(encoding="utf-8")
        if "android.permission.INTERNET" not in manifest:
            manifest = manifest.replace(
                "<application",
                '    <uses-permission android:name="android.permission.INTERNET" />\n    <application',
                1,
            )
            manifest_path.write_text(manifest, encoding="utf-8")
            print(f"[OK] Added INTERNET permission to {manifest_path}")
        else:
            print(f"[OK] INTERNET permission already present in {manifest_path}")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    gen_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "mobile" / "src-tauri" / "gen" / "android"
    patch_android_project(gen_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
