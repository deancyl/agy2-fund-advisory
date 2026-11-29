# -*- coding: utf-8 -*-
"""
AGY2 Phase 3 Windows 桌面端 Sidecar 与只读资源打包器 (scripts/build_desktop_sidecar.py)
====================================================================================
将 AGY2 FastAPI 量化引擎冻结为独立的无控制台 PyInstaller --onedir Sidecar，
并同步汇集前端静态产物 (`web/dist`) 与 9 个纯公开市场种子文件（0 个人隐私）到：
  desktop/src-tauri/resources/
    ├── sidecar/agy2-engine/agy2-engine.exe
    ├── web_dist/index.html (+ assets/)
    └── seed_data/(processed|master|macro|mart)/*
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
RESOURCES_DIR = ROOT_DIR / "desktop" / "src-tauri" / "resources"

sys.path.insert(0, str(AGY2_DIR))
from runtime_paths import PUBLIC_SEED_FILES


def _copy_web_dist(src_web: Path, dst_web: Path) -> None:
    if not (src_web / "index.html").is_file():
        raise FileNotFoundError(f"Missing built frontend: {src_web / 'index.html'}. Run `cd web && npm run build` first.")
    if dst_web.exists():
        shutil.rmtree(dst_web)
    shutil.copytree(src_web, dst_web)
    print(f"[OK] Staged web_dist -> {dst_web}")


def _copy_public_seeds(dst_seed: Path) -> None:
    if dst_seed.exists():
        shutil.rmtree(dst_seed)
    dst_seed.mkdir(parents=True, exist_ok=True)
    copied = 0
    for rel in PUBLIC_SEED_FILES:
        src = ROOT_DIR / "data" / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing public seed file: {src}")
        dst = dst_seed / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    print(f"[OK] Staged {copied} public seed files (0 personal data) -> {dst_seed}")


def _build_pyinstaller_sidecar(dst_sidecar: Path) -> None:
    work_dir = ROOT_DIR / "build" / "pyinstaller_sidecar"
    if dst_sidecar.exists():
        shutil.rmtree(dst_sidecar)
    dst_sidecar.mkdir(parents=True, exist_ok=True)

    local_hidden = [
        p.stem
        for p in sorted(AGY2_DIR.glob("*.py"))
        if p.stem not in {"app_gui", "__init__"}
    ]
    hidden_imports = [
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "scipy.optimize",
        "scipy.linalg",
        "scipy.special",
        "scipy.stats",
        "pyarrow.vendored.version",
        "multipart",
        "pypinyin",
    ] + local_hidden
    import importlib.util

    has_rapidocr = importlib.util.find_spec("rapidocr_onnxruntime") is not None
    if has_rapidocr:
        hidden_imports.extend(["rapidocr_onnxruntime", "onnxruntime", "cv2"])

    exclude_modules = [
        "streamlit",
        "tkinter",
        "matplotlib",
        "plotly",
        "pytest",
        "IPython",
        "jupyter",
        "notebook",
        "torch",
        "tensorflow",
        "shapely",
        "playwright",
        "selenium",
        "polars",
    ]

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        "agy2-engine",
        "--paths",
        str(AGY2_DIR),
        "--collect-data",
        "pypinyin",
        "--collect-data",
        "akshare",
        "--collect-all",
        "py_mini_racer",
        "--distpath",
        str(dst_sidecar),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(work_dir),
    ]
    if has_rapidocr:
        cmd.extend(["--collect-all", "rapidocr_onnxruntime", "--collect-binaries", "onnxruntime"])
    for hi in hidden_imports:
        cmd.extend(["--hidden-import", hi])
    for ex in exclude_modules:
        cmd.extend(["--exclude-module", ex])
    cmd.append(str(AGY2_DIR / "api_server.py"))

    print("[INFO] Building PyInstaller sidecar:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(ROOT_DIR))

    exe_path = dst_sidecar / "agy2-engine" / ("agy2-engine.exe" if sys.platform == "win32" else "agy2-engine")
    if not exe_path.is_file():
        raise FileNotFoundError(f"Expected sidecar binary not found: {exe_path}")
    print(f"[OK] Built frozen sidecar -> {exe_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage AGY2 desktop sidecar & public resources for Tauri 2.")
    parser.add_argument("--skip-pyinstaller", action="store_true", help="Only stage web_dist and public seed_data")
    parser.add_argument("--resources-dir", default=str(RESOURCES_DIR), help="Target resources staging directory")
    parser.add_argument("--web-dist-dir", default=str(ROOT_DIR / "web" / "dist"), help="Built web/dist directory")
    args = parser.parse_args()

    res_dir = Path(args.resources_dir).resolve()
    src_web = Path(args.web_dist_dir).resolve()
    res_dir.mkdir(parents=True, exist_ok=True)
    _copy_web_dist(src_web, res_dir / "web_dist")
    _copy_public_seeds(res_dir / "seed_data")
    if not args.skip_pyinstaller:
        _build_pyinstaller_sidecar(res_dir / "sidecar")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
