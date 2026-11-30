# AGY2-FundAdvisory 原生 Android 客户端（Jetpack Compose + Rust `agy2-core`）独立仓库开发指南

> 本文档面向计划新建的**独立原生 Android 仓库**（建议命名 `agy2-fund-advisory-android`），用于在不破坏当前主仓库（`deancyl/agy2-fund-advisory`）的前提下，基于 **Kotlin + Jetpack Compose + Material 3** 重建 100% 原生 Android UI，同时**零重写复用主仓库的纯 Rust 量化内核 `mobile/agy2-core`**，并保证未来新 App 可直接**无缝覆盖升级**当前 Tauri 2 Android 版本且 100% 保留用户本地账本。

---

## 一、核心架构与无缝覆盖升级铁律

### 1. 架构分层（UI 全原生 × 算法零重写）
```
┌──────────────────────────────────────────────────────────┐
│  Jetpack Compose + Material 3 原生界面 (Kotlin)          │
│  • 4 大一级导航：量化方案 / 市场信号 / 持仓风控 / 调仓执行  │
│  • 原生图表 (Vico / Canvas)、原生手势、60/120Hz 流畅滚动   │
│  • 原生能力：BiometricPrompt / SAF / AlarmManager / ML   │
├──────────────────────────────────────────────────────────┤
│  UniFFI / JNI 轻量桥接层 (Rust → Kotlin Coroutines)       │
│  • 单一核心入口：dispatch(method, url, bodyJson) -> JSON  │
│  • 避免手写 35+ JNI 函数，自动继承主仓库所有新路由！       │
├──────────────────────────────────────────────────────────┤
│  主仓库纯 Rust 量化核心 (mobile/agy2-core · Git Submodule)│
│  • 协方差 ERC / 4模型优化 / 1000路径 Block-Bootstrap MC   │
│  • 东财批量实时估值 / 60日估值误差校准 / 收益三归因       │
│  • 本地 JSON 私有账本 + 每日 data-latest 镜像热更新       │
└──────────────────────────────────────────────────────────┘
```

### 2. 无缝覆盖升级三大不可变契约（与主仓库完全对齐）
若希望老用户从当前 Tauri Android 版直接覆盖安装未来的 Compose 原生版、**不卸载且零数据丢失**，以下三项必须严格保持一致：
1. **包名（`applicationId`）**：固定为 **`com.agy2.fundadvisory`**。
2. **发布签名密钥（Release Keystore）**：复用同一把 27 年持久 PKCS12 签名密钥（仓库 Secrets `ANDROID_KEYSTORE_BASE64 / PASSWORD / ALIAS / KEY_PASSWORD`），并在 CI 中强校验签名证书 SHA-256 指纹。
3. **版本码与数据目录**：
   - `versionCode` 必须严格大于旧版（主仓库按 `major * 1_000_000 + minor * 1_000 + patch` 递增，例如 `v2.7.2` 对应 `2007002`）；
   - 数据目录继续指向 `context.filesDir`（与 Tauri `app_data_dir()` 一致），直接复用既有 `ledgers_mobile.json`、`holding_hwm_cache.json`、`valuation_error_ledger.json`、`cashflows_*.json`、`agy2-mobile-compact-v1.tar.gz`。

---

## 二、与主仓库能力自动同步协议（核心机制）

本仓库最大的工程风险是**与主仓库能力脱节**。因此强制建立「**单源内核 + 路由契约差分 + 自动同步工作流**」三层同步机制：

### 1. Submodule 锁定主仓库 `mobile/agy2-core`
在独立 Android 仓库中将主仓库挂载为只读 Submodule（`upstream/agy2-main`），Cargo 直接依赖：
```toml
[dependencies]
agy2-core = { path = "../upstream/agy2-main/mobile/agy2-core" }
```
- **好处**：主仓库在 `agy2-core` 中新增的任何量化算法、风控规则、东财行情接口、估值校准或收益归因计算，独立仓库只需 `git submodule update --remote` + `cargo test` 即可 100% 同步获得，**零算法重复开发**。

### 2. 单一 JSON 调度器 + 路由契约自动比对（防漏接新功能）
独立仓库通过统一 JNI 入口调用 `Agy2Engine::dispatch(method, url, body)`，并在仓库根维护 `SYNC_MANIFEST.json` 记录上次同步的主仓库版本与已覆盖路由集合。

每周/每次主仓库发版时，运行以下同步校验脚本（或配置 GitHub Actions `repository_dispatch` 自动提 PR）：
```bash
# 1. 拉取主仓库最新 Tag
git -C upstream/agy2-main fetch --tags
LATEST_TAG=$(git -C upstream/agy2-main describe --tags --abbrev=0)

# 2. 提取主仓库 agy2-core 全部路由清单
grep -oE '"/api/v1/[^"]+"' upstream/agy2-main/mobile/agy2-core/src/router.rs | sort -u > /tmp/upstream_routes.txt

# 3. 与当前原生 App 已对接的 Kotlin API Client 路由比对，自动输出新增/变更清单
diff -u kotlin_client_routes.txt /tmp/upstream_routes.txt
```
当主仓库新增任意路由（例如 `/api/v1/valuation/calibration`、`/api/v1/diagnose/macro_fundamental`、`/api/v1/audit/paper_trading`），CI 自动在独立仓库生成带 **新增路由、JSON Schema 变更与对应主仓库 Commit Diff** 的同步 Issue/PR，确保原生 Android 端按清单精准跟进。

### 3. 当前主仓库核心能力与路由全量基线（截至 `v2.7.3`）
| 模块 | 主仓库 `agy2-core` 路由 | 原生 Compose 页面映射 |
|---|---|---|
| 健康与湖仓热更 | `GET /api/v1/health`, `GET /api/v1/lakehouse/status`, `POST /api/v1/lakehouse/sync_daily` | 设置与数据中心页（SHA256 热更新） |
| 市场信号与宏观 | `GET /api/v1/overview`, `GET /api/v1/diagnose/ten_dim_votes`, `GET /api/v1/diagnose/macro_fundamental`, `GET /api/v1/tools/etf_premiums`, `GET /api/v1/charts/crowding_quadrant` | Tab 2「市场信号」（原生指数条 + 宏观景气卡 + 排雷 + 拥挤度散点图） |
| 模型实盘与归因 | `GET /api/v1/audit/paper_trading`, `GET /api/v1/audit/trackers`, `POST /api/v1/shadow/freeze` | Tab 2「模型组合实盘追踪」& Tab 3「收益归因拆解 / 基准对照」 |
| 持仓与估值校准 | `GET /api/v1/holdings`, `GET /api/v1/valuation/calibration`, `POST /api/v1/holdings/reconcile`, `POST /api/v1/holdings/cash`, `DELETE /api/v1/holdings/{code}` | Tab 3「持仓风控」（原生卡片列表 + 行内编辑 + 估值偏差星标） |
| 资金流水与 XIRR | `GET/POST/DELETE /api/v1/ledger/cashflows`, `POST /api/v1/ledger/cashflows/seed_opening` | 持仓风控 → 资金流水 BottomSheet |
| 风险透视与压测 | `GET /api/v1/diagnose/exposure`, `risk_check`, `overlap`, `stress_test` | Tab 3 子页「资产与重叠」「归因与压测」 |
| 量化方案求解 | `POST /api/v1/quant/solve`, `GET /api/v1/quant/solve/{id}`, `GET /api/v1/recommend/blueprint`, `charts/backtest_curves`, `charts/scenario_backtest`, `POST /api/v1/plan/staged_entry` | Tab 1「量化方案」（原生参数滑块 + 净值曲线 + 极端修复分布） |
| 调仓执行与打卡 | `GET /api/v1/rebalance`, `GET/POST /api/v1/rebalance/checkin`, `POST /api/v1/cashflow/plan`, `GET /api/v1/trading/cutoff_brief`, `GET /api/v1/tools/dividend_advice` | Tab 4「调仓执行」（原生 Checklist + 系统分享 + 14:25 提醒） |
| 检索与单基档案 | `GET /api/v1/funds/search`, `GET /api/v1/funds/{code}/detail`, `GET/POST/DELETE /api/v1/watchlist` | 全局搜索页 + 单基详情页（前十大重仓/基金经理/净值曲线） |
| 账本导入与冷备 | `GET/POST /api/v1/ledgers`, `POST /api/v1/ledgers/active`, `POST /api/v1/import/text`, `POST /api/v1/import/commit`, `GET /api/v1/backups`, `POST /api/v1/backups/restore` | 账本管理中心（文本粘贴 + 端侧离线 OCR + SAF 备份导出） |

#### v2.7.3 接口字段增量契约（原生客户端同步必读）
1. `GET /api/v1/overview`：
   - 新增 `"index_feed_status": "live" | "offline"`；
   - `indices` 在离线无快照时 `point` 与 `change_pct` 返回 `null` 并带 `"unavailable_reason": "offline"`（严禁再用基金净值替代指数点位）；
   - `is_official_nav` 仅当 `holding_count > 0` 且全部持仓为官方净值时为 `true`（0 持仓必为 `false`）。
2. `GET /api/v1/diagnose/ten_dim_votes`：
   - 顶层新增 `"valid_count"` 与 `"effective_vote_count"`；
   - `votes[]` 每项新增 `"data_status": "ok" | "missing" | "stale"`（及 Python 侧 `"factor_group"`），缺失/陈旧维度不计入有效票数。
3. `GET /api/v1/audit/paper_trading`（`schema_version: "2.0"`）：
   - `tiers[]`（Track A `backtest_pit`）每档新增 `track_type`、`survivorship_note`、`ci_vs_hs300`、`ci_vs_5050`（含 `status: "ok" | "insufficient", n_days, ann_excess_pct, ci90_low_pct, ci90_high_pct, significant`）；
   - 新增顶层 `"production_live": { "started_at", "live_forward_days", "tiers": [...] }`（Track B 生产策略纯前向实盘）。

---

## 三、原生 Android 专属体验与安全基线（独立仓库必做项）

1. **安全基线（Fail-Closed）**：
   - `android:allowBackup="false"`、`android:usesCleartextTraffic="false"`；
   - `FLAG_SECURE` 隐私防截屏开关（**默认关闭**，用户按需开启并持久化于 DataStore）；
   - `BiometricPrompt` 生物识别/锁屏保护（默认关闭，用户按需开启）；
   - CI 签名严禁命令行传递密码（使用 `env:`），Tag 发布缺失 Secret 直接失败，校验公钥指纹一致。
2. **原生交互与性能**：
   - 原生 `LazyColumn` + `PullToRefreshBox` + Material 3 过渡动画；
   - 预测性返回手势（Android 13+ Predictive Back）；
   - 系统级 SAF 导入导出、系统分享面板、工作日 14:25 `AlarmManager` 离线提醒、细腻触感反馈。
3. **中国大陆无代理离线截图 OCR 规划**：
   - **严禁依赖运行时从 Google Play 下载模型的 ML Kit 方案**（中国大陆无代理必失败）；
   - 推荐使用 **RapidOCR / PaddleOCR v4 Mobile（ONNX Runtime Android / NCNN）** 按需下载模型或内置量化版中文模型（~8MB），将识别文本直接送入 `POST /api/v1/import/text` 复用主仓库同一套持仓解析引擎。

---

## 四、推荐目录结构与 CI 构建清单

```text
agy2-fund-advisory-android/
├── upstream/agy2-main/          # Git Submodule 指向主仓库
├── rust-bridge/                 # UniFFI / JNI 薄封装，依赖 upstream/.../mobile/agy2-core
├── app/
│   ├── src/main/java/com/agy2/fundadvisory/
│   │   ├── core/Agy2CoreBridge.kt
│   │   ├── data/                # Repository + DataStore 偏好设置
│   │   ├── ui/                  # Compose 4大Tab + 主题（私行藏青 #0A1628 + 琥珀金）
│   │   └── platform/            # Biometric / SAF / AlarmReminder / OfflineOcr
│   └── build.gradle.kts         # 4 ABI split: arm64-v8a / armeabi-v7a / x86_64 / x86 + universal
├── scripts/check_upstream_parity.py  # 自动比对主仓库路由与能力更新
└── .github/workflows/
    ├── ci-and-parity.yml        # Kotlin 单元测试 + Rust 核心测试 + 主仓库路由一致性检查
    └── release-android.yml      # 四架构 APK 构建 + 持久密钥签名 + SHA256SUMS 校验
```

---

## 五、分阶段落地里程碑

- **M1（骨架与内核连通 · 1 周）**：建仓、挂 Submodule、打通 `rust-bridge` 四架构 `.so` 交叉编译与 `dispatch()` 联调，完成同包名同密钥无缝覆盖升级实机验证。
- **M2（4 大核心页面原生化 · 2 周）**：按私行级视觉与排版规范实现「量化方案 / 市场信号 / 持仓风控 / 调仓执行」及全量原生图表。
- **M3（原生能力与离线 OCR · 1 周）**：落地生物识别锁、SAF 备份、14:25 提醒与无代理离线中文 OCR（ONNX/RapidOCR），接入 `check_upstream_parity.py` 自动化同步门禁。
