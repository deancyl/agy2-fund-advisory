# AGY2-FundAdvisory 工作区开发准则

本文件仅常驻防误改红线与核心不变量；五层 DAG、`domain_models.py`、`runtime_paths.py` 与目录职责见 [ARCHITECTURE.md](ARCHITECTURE.md)，业务公式见 `docs/investment_advisory_guide.md`。

## 1. 架构、多端与公开仓边界
- **改码位置**：现役后端/API 位于 `AGY2_FundAdvisory/`（根目录 11 个 `.py` 仅为兼容转发壳）；现役端侧为 `web/`（React 19 + TS + Tailwind v4）、`desktop/`（Tauri 2 Windows）、`mobile/`（Tauri 2 + `mobile/agy2-core` Rust）。`app_gui.py`（Streamlit）已**冻结维护**，除非明确要求，不向其堆叠新功能或新约束。
- **公开仓数据红线**：`data/` 下仅 `.gitignore` 白名单放行的公共基准种子可入库；私有持仓/流水（`投资组合/`、`portfolio_ledger.json`、`data/ledgers/`、`data/cashflows_*.json`、`data/holding_hwm_cache.json`）及本机绝对路径**严禁**写入规则、文档、测试或 Git 提交。
- **契约同步**：改 `AGY2_FundAdvisory/api_server.py` 接口时按需同步 `docs/openapi_v1.json`（`--export-openapi`）；改公开数据包格式或 `mobile/agy2-core` 时必须保证 Python–Rust 双端契约一致。

## 2. 量化、估值与场外业务不变量
- **真数据与动态实算**：遵循「L1 权威联网接口 → L2 本地 Parquet/DuckDB 湖仓 → L3 断网兜底（显式标 `is_fallback=True`）」；派生指标动态计算，测试隔离统一用 `AGY2_DATA_DIR`，不篡改真实账本或调大容差凑通过。
- **官方净值与盘中估值**：收盘官方净值（校验日期 ≥ 最近已收盘交易日）优先且确认后禁被覆盖；盘中及未发布窗口优先原样采用东财 `FundMNFInfo` / 天天基金 `fundgz` 当日有效官方实时估值；仅在无官方估值或离线测试时启用穿透估算。
- **批量非阻塞与场外口径**：多基刷新走 `prefetch_batch_fund_quotes` 批量并发 + 单次写盘（禁触发慢速历史爬虫）；仅推荐场外可买基金，不向场外买家推荐场内 ETF 代码，保留 7 天免罚赎回红线与 A/C 类费率映射；碎片尾仓清扫与核心底仓减仓语义严格区分（阈值以代码与 `tests/` 为准）。

## 3. 只读裁判红线与分端验证（对齐 `.github/workflows/ci-quality-gate.yml`）
- **严禁修改**（SHA-256 锁定）：`AGY2_FundAdvisory/judge_engine.py`、`AGY2_FundAdvisory/holdout_vault.py`、`AGY2_FundAdvisory/AGENT_SPEC.md`、根目录 `tests/test_infra.py`（权威副本，非 `AGY2_FundAdvisory/tests/test_infra.py`），以及 `DataLoader.simulate_execution` 默认签名与扣费实现。
- **按改动范围执行针对性校验**（无 Streamlit 改动时不跑依赖 `:8585` 的 `verify_g46` UI 门禁）：
  - 改裁判/核心量化/API：`py -3 scripts/verify_readonly_hashes.py` 及对应 `tests/test_*.py`（CI 主套件清单见 `.github/workflows/ci-quality-gate.yml`）；
  - 改 `web/`：`web/` 下 `npm run build`（含 `tsc -b && vite build`）；
  - 改 `mobile/agy2-core` 或紧凑包格式：先跑 `scripts/build_daily_public_bundle.py --skip-network --output-dir <tmp>`，再于 `mobile/agy2-core` 带 `AGY2_TEST_COMPACT_BUNDLE` 与 `AGY2_REQUIRE_REAL_BUNDLE=1` 跑 `cargo test --release`。
