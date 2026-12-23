# -*- coding: utf-8 -*-
"""
AGY2 v2.7.2 安全加固、无缝升级与 Android 原生桥接门禁测试
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def test_local_api_auth_token_and_dns_rebinding_guard(monkeypatch):
    import api_server

    monkeypatch.setenv("AGY2_AUTH_TOKEN", "test_secret_token_272_abcdef")
    client = TestClient(api_server.app)

    # 1. Health endpoint remains accessible without token (for Sidecar ready probe)
    r_h = client.get("/api/v1/health")
    assert r_h.status_code == 200
    assert r_h.headers.get("x-content-type-options") == "nosniff"
    assert r_h.headers.get("x-frame-options") == "DENY"

    # 2. Protected API rejects missing or wrong token with 401
    r_no = client.get("/api/v1/ledgers")
    assert r_no.status_code == 401
    r_bad = client.get("/api/v1/ledgers", headers={"X-AGY2-Token": "wrong"})
    assert r_bad.status_code == 401
    # Docker HEALTHCHECK endpoint alignment: /api/v1/lakehouse/status stays protected
    r_lh_no = client.get("/api/v1/lakehouse/status")
    assert r_lh_no.status_code == 401
    r_lh_ok = client.get("/api/v1/lakehouse/status", headers={"X-AGY2-Token": "test_secret_token_272_abcdef"})
    assert r_lh_ok.status_code == 200

    # 3. Protected API succeeds with exact X-AGY2-Token
    r_ok = client.get("/api/v1/ledgers", headers={"X-AGY2-Token": "test_secret_token_272_abcdef"})
    assert r_ok.status_code == 200

    # 4. DNS-Rebinding Host header rejected with 403
    r_rebind = client.get(
        "/api/v1/health",
        headers={"Host": "evil-rebind.example.com:8000"},
    )
    assert r_rebind.status_code == 403

    # 4b. AGY2_ALLOWED_HOSTS=LAN validates real RFC1918 IPv4 and rejects invalid octets
    monkeypatch.setenv("AGY2_ALLOWED_HOSTS", "LAN")
    assert client.get("/api/v1/health", headers={"Host": "192.168.10.20:8000"}).status_code == 200
    assert client.get("/api/v1/health", headers={"Host": "nas.local:8000"}).status_code == 200
    assert client.get("/api/v1/health", headers={"Host": "999.999.999.999:8000"}).status_code == 403
    assert client.get("/api/v1/health", headers={"Host": "evil.example.com:8000"}).status_code == 403

    # 4c. Bare wildcard "*" must NEVER disable DNS-Rebinding guard
    monkeypatch.setenv("AGY2_ALLOWED_HOSTS", "*")
    assert client.get("/api/v1/health", headers={"Host": "evil.example.com:8000"}).status_code == 403
    monkeypatch.delenv("AGY2_ALLOWED_HOSTS", raising=False)

    # 5. Root HTML injects meta session token with no-store cache header (if web/dist exists)
    if (ROOT_DIR / "web" / "dist" / "index.html").is_file():
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert 'name="agy2-session-token" content="test_secret_token_272_abcdef"' in r_root.text
        assert "no-store" in r_root.headers.get("cache-control", "")


def test_android_patch_script_security_and_default_off_privacy_shield(tmp_path):
    sys.path.insert(0, str(ROOT_DIR / "scripts"))
    import patch_android_edge_to_edge as patcher

    pkg_dir = tmp_path / "app" / "src" / "main" / "java" / "com" / "agy2" / "fundadvisory"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "MainActivity.kt").write_text("package com.agy2.fundadvisory\nclass MainActivity : TauriActivity()\n", encoding="utf-8")
    manifest_p = tmp_path / "app" / "src" / "main" / "AndroidManifest.xml"
    manifest_p.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <application android:label="AGY2" android:allowBackup="true">\n'
        '    </application>\n'
        '</manifest>\n',
        encoding="utf-8",
    )

    patcher.patch_android_project(tmp_path)

    manifest_out = manifest_p.read_text(encoding="utf-8")
    assert 'android:allowBackup="false"' in manifest_out
    assert 'android:usesCleartextTraffic="false"' in manifest_out
    assert "android.permission.USE_BIOMETRIC" in manifest_out
    assert "android.permission.POST_NOTIFICATIONS" in manifest_out
    assert "CutoffReminderReceiver" in manifest_out

    kt_out = (pkg_dir / "MainActivity.kt").read_text(encoding="utf-8")
    assert "getBoolean(KEY_PRIVACY_SHIELD, false)" in kt_out
    assert "getBoolean(KEY_BIOMETRIC_LOCK, false)" in kt_out
    assert "FLAG_SECURE" in kt_out
    assert '"AGY2Native"' in kt_out
    assert "ACTION_CREATE_DOCUMENT" in kt_out
    assert (pkg_dir / "CutoffReminderReceiver.kt").is_file()


def test_desktop_and_mobile_csp_nsis_hook_and_compose_dev_guide():
    d_cfg = json.loads((ROOT_DIR / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    m_cfg = json.loads((ROOT_DIR / "mobile" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert isinstance(d_cfg["app"]["security"]["csp"], str) and "default-src" in d_cfg["app"]["security"]["csp"]
    assert isinstance(m_cfg["app"]["security"]["csp"], str) and "default-src" in m_cfg["app"]["security"]["csp"]
    assert d_cfg["bundle"]["windows"]["nsis"].get("installerHooks") == "./nsis/hooks.nsh"
    hooks_txt = (ROOT_DIR / "desktop" / "src-tauri" / "nsis" / "hooks.nsh").read_text(encoding="utf-8")
    assert "NSIS_HOOK_PREINSTALL" in hooks_txt and "agy2-engine.exe" in hooks_txt

    guide = ROOT_DIR / "docs" / "ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md"
    assert guide.is_file()
    g_txt = guide.read_text(encoding="utf-8")
    assert "com.agy2.fundadvisory" in g_txt and "agy2-core" in g_txt
