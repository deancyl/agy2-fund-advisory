# AGY2-FundAdvisory v2.6.0 · 三端能力完整对齐设计方案（Web vs Windows 桌面端 vs Android 移动端）

## 1. 审计结论（零粉饰实话）
- **本地 Python Web (`AGY2_FundAdvisory/api_server.py`)**：100% 基准基线（52 个 `/api/v1/*` 路由）。
- **Windows 桌面端 (`desktop/src-tauri/` + PyInstaller Sidecar)**：真实继承度 **~95%**。唯一真实功能缺口是 `scripts/build_desktop_sidecar.py` 排除了 `rapidocr_onnxruntime` / `onnxruntime` / `cv2`，导致冻结安装版无法执行「长截图切片 OCR 导入」（静默返回空列表）。
- **Android 移动端 (`mobile/agy2-core` + `mobile/src-tauri`)**：`v2.5.0` 初版真实继承度仅 **~55%**，存在 8 处必须彻底修复的能力断层与违宪写死项：
  - **A1 (P0)**：`POST /api/v1/lakehouse/sync_daily` 为空壳，无法真正拉取云端 `data-latest` 紧凑包并 SHA256 热更新；
  - **A2 (P0)**：`GET /api/v1/holdings` / `/overview` 不联网拉取东财 `FundMNFInfo` 批量官方净值与实时估值，28,000+ 湖仓外持仓永远 `0.00%`；
  - **A3 (P0)**：`/api/v1/funds/search` 仅能搜 269 只且无拼音支持；`/api/v1/funds/{code}/detail` 缺少基金经理、前十大重仓、行业分布与公告；
  - **A4 (P1)**：`/api/v1/tools/etf_premiums` 返回空壳 `[]`；
  - **A5 (P0 违宪)**：`/api/v1/diagnose/overlap` 为空壳；`/api/v1/diagnose/stress_test` 写死 `-3.1% / -11.5%`；
  - **A6 (P1)**：`/api/v1/rebalance` 缺少 `goal_comparison`（调仓前后达标率变化）、`c_replace`（C转A置换）与 `quota_split_plans`（限购拆单）；
  - **A7 (P0 违宪)**：`quant_engine.rs` 中 4 套模型权重区分度弱、`monte_carlo_prob_pct` 复用历史率、`recovery_prob_within_3y_pct: 91.5` 与 `completed_cycles_count: 2` 为静态写死数字、`full_cycles.items` 为空；
  - **A8 (P1)**：`/api/v1/shadow/freeze` 与 `/api/v1/audit/trackers` 未真正持久化影子基线与前瞻对比；文本粘贴导入仅识别 6 位代码不支持中文名模糊检索。

## 2. 彻底修复技术路线
### Track 1 — Windows 桌面端（95% → 100%）
1. `scripts/build_desktop_sidecar.py` 与 `.github/workflows/release-desktop-windows.yml` 完整纳入 `rapidocr-onnxruntime`（PP-OCRv4 中文离线引擎），彻底恢复冻结版「长截图切片 OCR 导入持仓」；
2. 同步升级至 `v2.6.0` 重新打包 Windows NSIS 安装器。

### Track 2 — Android 移动端（55% → 96%+，零写死、零空壳）
1. **引入 `mobile/agy2-core/src/live_net.rs`**（基于纯 Rust `ureq` + `rustls` TLS，无 OpenSSL 依赖，无浏览器 CORS 限制，具备优雅断网回落）：
   - **A1**：`sync_remote_compact_bundle` 真正拉取 `data-latest` `manifest.json` + `agy2-mobile-compact-v1.tar.gz`（国内代理镜像 `gh-proxy.com`/`ghfast.top` + 直连 GitHub 多路回退 + SHA256 校验 + 原子落盘 + 内存热重载）；
   - **A2**：`fetch_batch_fund_quotes` 单次批量调东财 `FundMNFInfo` 获取任意 28,000+ 只持仓基金官方收盘净值与盘中实时估值（90 秒缓存 + 严格遵守官方净值主权）；
   - **A3**：`search_eastmoney_funds` 接入东财 `FundSearchAPI` 支持 28,000+ 基金中文/拼音/代码检索；`fetch_fund_detail_live` 拉取真实基金经理、季报前十大重仓股、资产/行业分布、公司规模与公告；
   - **A4**：`fetch_live_etf_premiums` 拉取东财 `push2` 现价 vs IOPV 实时计算 8 大跨境/黄金 ETF 溢价率；
   - **A5**：`diagnose/overlap` 基于实时季报前十大重仓股实算两两重仓重合度；`diagnose/stress_test` 基于用户真实持仓权重与湖仓协方差动态计算 4 大压力情景（消灭写死数字）；
   - **A6**：`rebalance` 补齐真实 `goal_comparison`（当前持仓 vs 目标方案滚窗达标率对比）、`c_replace`（持有 ≥ 30 天 C 类转 A 类省费建议）与 `quota_split_plans`（日限购自动拆单日历）；
   - **A7**：`quant_engine.rs` 升级为 **真协方差 ERC 迭代求解器 + 4 套模型独立数学目标 + 1,000 路径真 Block-Bootstrap 蒙特卡洛（保证 `CVaR >= VaR`）+ 真实多事件历史修复与完整牛熊周期扫描**，彻底清零一切写死常量；
   - **A8**：落地本地影子基线（`shadow_baselines.json`）与前瞻审计追踪（`forward_audit.json`），文本导入支持中文名联查东财 28,000+ 基金与 `万/元/盈/亏` 语义解析。
   - **关于 Android 截图 OCR 的透明边界**：不在 9MB APK 内硬塞 80MB ONNX 模型，而是借助 Android 原生相册长按提取文字 + 升级后的全市场中文名智能文本粘贴引擎无缝导入。

## 3. 验收红线
- Windows：`test_phase3_desktop_tauri.py` + `release-desktop-windows.yml` 冻结沙盒烟测与 NSIS 构建全绿；
- Android：`cargo test`（覆盖真 MC 满足 `CVaR >= VaR`、4 模型权重分化、真压力测试随持仓变动、真实全周期扫描、真重仓/影子持久化、真 `rebalance` C转A 与限购拆单）全绿 + `release-android.yml` 全部 4 个 NDK ABI (`arm64-v8a`/`armeabi-v7a`/`x86_64`/`x86`) + `universal` 5 个签名 APK 全绿挂载至 `v2.6.0` Release。
