# -*- coding: utf-8 -*-
"""Phase 3 Tauri 2 Desktop Client & Sidecar Contract Tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
if str(AGY2_DIR) not in sys.path:
    sys.path.insert(0, str(AGY2_DIR))


def test_api_v1_health_and_web_dist_env_resolution(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import api_server

    client = TestClient(api_server.app)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["version"] == "2.8.7"
    assert isinstance(data["pid"], int) and data["pid"] > 0
    assert Path(data["data_dir"]).exists()

    # Verify AGY2_WEB_DIST_DIR override is respected by _resolve_web_dist_dir()
    fake_dist = tmp_path / "custom_web_dist"
    fake_dist.mkdir(parents=True, exist_ok=True)
    (fake_dist / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    monkeypatch.setenv("AGY2_WEB_DIST_DIR", str(fake_dist))
    assert api_server._resolve_web_dist_dir() == fake_dist.resolve()


def test_tauri2_desktop_scaffold_icons_and_windows_safety_invariants():
    tauri_dir = ROOT_DIR / "desktop" / "src-tauri"
    conf_path = tauri_dir / "tauri.conf.json"
    bundle_conf_path = tauri_dir / "tauri.bundle.conf.json"
    cap_path = tauri_dir / "capabilities" / "default.json"
    splash_path = ROOT_DIR / "desktop" / "splash" / "index.html"
    sidecar_rs = tauri_dir / "src" / "sidecar.rs"
    main_rs = tauri_dir / "src" / "main.rs"

    for p in (
        conf_path,
        bundle_conf_path,
        cap_path,
        splash_path,
        sidecar_rs,
        main_rs,
        tauri_dir / "icons" / "icon.ico",
        tauri_dir / "icons" / "32x32.png",
        tauri_dir / "icons" / "128x128.png",
        tauri_dir / "icons" / "128x128@2x.png",
    ):
        assert p.is_file(), f"Missing Phase 3 desktop artifact: {p}"

    conf = json.loads(conf_path.read_text(encoding="utf-8"))
    assert conf["identifier"] == "com.agy2.fundadvisory"
    assert conf["app"]["withGlobalTauri"] is True
    assert "nsis" in conf["bundle"]["targets"]

    bundle_conf = json.loads(bundle_conf_path.read_text(encoding="utf-8"))
    assert "resources/**/*" in bundle_conf["bundle"]["resources"]

    cap = json.loads(cap_path.read_text(encoding="utf-8"))
    assert "main" in cap["windows"]

    sidecar_src = sidecar_rs.read_text(encoding="utf-8")
    assert "CREATE_NO_WINDOW" in sidecar_src
    assert "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE" in sidecar_src
    assert "/api/v1/health" in sidecar_src

    main_src = main_rs.read_text(encoding="utf-8")
    assert 'windows_subsystem = "windows"' in main_src
    assert "tauri_plugin_single_instance" in main_src
    assert "TrayIconBuilder" in main_src
    assert "WindowEvent::CloseRequested" in main_src

    # Full parity invariant: frozen desktop sidecar must include offline screenshot OCR support
    sidecar_builder = (ROOT_DIR / "scripts" / "build_desktop_sidecar.py").read_text(encoding="utf-8")
    assert "--collect-all" in sidecar_builder and "rapidocr_onnxruntime" in sidecar_builder
    assert '"rapidocr_onnxruntime",\n' not in sidecar_builder.split("exclude_modules")[1].split("]")[0]


def test_desktop_resource_staging_zero_private_data(tmp_path):
    res_dir = tmp_path / "staged_resources"
    web_dist = ROOT_DIR / "web" / "dist"
    if not (web_dist / "index.html").is_file():
        web_dist = tmp_path / "ci_web_dist"
        web_dist.mkdir(parents=True, exist_ok=True)
        (web_dist / "index.html").write_text("<!doctype html><title>AGY2</title>", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT_DIR / "scripts" / "build_desktop_sidecar.py"),
            "--skip-pyinstaller",
            "--resources-dir",
            str(res_dir),
            "--web-dist-dir",
            str(web_dist),
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT_DIR),
        timeout=60,
    )
    assert proc.returncode == 0, f"Staging failed:\n{proc.stdout}\n{proc.stderr}"

    assert (res_dir / "web_dist" / "index.html").is_file()
    seed_dir = res_dir / "seed_data"
    assert (seed_dir / "master" / "fund_catalog.parquet").is_file()
    assert (seed_dir / "processed" / "market_elite_nav_matrix.parquet").is_file()

    # Privacy invariant: zero personal ledgers, cashflows, or backups in staged resources
    for f in res_dir.rglob("*"):
        if f.is_file():
            rel = f.relative_to(res_dir).as_posix().lower()
            assert not any(
                priv in rel for priv in ("ledger", "cashflow", "backup", "portfolio_watchdog", "audit")
            ), f"Private file leaked into desktop resources: {rel}"
