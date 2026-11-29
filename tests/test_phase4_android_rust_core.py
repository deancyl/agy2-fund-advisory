# -*- coding: utf-8 -*-
"""Phase 4 Tauri 2 Android + Pure-Rust Local Quant Light Core Contract Tests."""

from __future__ import annotations

import json
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_phase4_android_rust_core_scaffold_and_dual_transport():
    core_dir = ROOT_DIR / "mobile" / "agy2-core"
    tauri_dir = ROOT_DIR / "mobile" / "src-tauri"
    wf_path = ROOT_DIR / ".github" / "workflows" / "release-android.yml"
    client_ts = (ROOT_DIR / "web" / "src" / "api" / "client.ts").read_text(encoding="utf-8")

    required_files = [
        core_dir / "Cargo.toml",
        core_dir / "src" / "lib.rs",
        core_dir / "src" / "compact_bundle.rs",
        core_dir / "src" / "live_net.rs",
        core_dir / "src" / "quant_engine.rs",
        core_dir / "src" / "ledger_store.rs",
        core_dir / "src" / "router.rs",
        tauri_dir / "Cargo.toml",
        tauri_dir / "build.rs",
        tauri_dir / "tauri.conf.json",
        tauri_dir / "capabilities" / "default.json",
        tauri_dir / "src" / "lib.rs",
        tauri_dir / "src" / "main.rs",
        tauri_dir / "icons" / "icon.png",
        wf_path,
    ]
    for p in required_files:
        assert p.is_file(), f"Missing Phase 4 Android/Rust artifact: {p}"

    # Verify Tauri mobile config points directly to React web/dist & uses same bundle identifier
    conf = json.loads((tauri_dir / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["identifier"] == "com.agy2.fundadvisory"
    assert conf["build"]["frontendDist"] == "../../web/dist"
    assert conf["app"]["withGlobalTauri"] is True

    # Verify Tauri Android lib exposes mobile_entry_point & agy2_api command
    lib_rs = (tauri_dir / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "tauri::mobile_entry_point" in lib_rs
    assert "fn agy2_api(" in lib_rs

    # Verify frontend dual-transport routes tauri.localhost to agy2_api while keeping desktop HTTP intact
    assert "getTauriLocalCoreInvoke" in client_ts
    assert "tauri.localhost" in client_ts
    assert "agy2_api" in client_ts

    # Verify Android status-bar safe-area patch script exists and is wired into workflow
    wf_txt = wf_path.read_text(encoding="utf-8")
    patch_py = ROOT_DIR / "scripts" / "patch_android_edge_to_edge.py"
    assert patch_py.is_file(), "Missing Android edge-to-edge safe-area patch script"
    patch_src = patch_py.read_text(encoding="utf-8")
    assert "setOnApplyWindowInsetsListener" in patch_src
    assert "displayCutout" in patch_src
    assert "patch_android_edge_to_edge.py" in wf_txt

    # Verify GitHub Actions workflow builds all 4 official Android NDK ABIs + universal APK with signing
    for abi in (
        "aarch64-linux-android",
        "armv7-linux-androideabi",
        "x86_64-linux-android",
        "i686-linux-android",
        "arm64-v8a",
        "armeabi-v7a",
        "x86_64",
        "x86",
        "universal",
        "--split-per-abi",
        "apksigner sign",
    ):
        assert abi in wf_txt, f"Android workflow missing ABI/signing token: {abi}"
