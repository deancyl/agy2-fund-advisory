# AGY2-FundAdvisory v2.7.0 · 三大机构级量化投研闭环设计方案（纯客观结构化数据驱动）

## 1. 背景与核心目标
针对“专业买方 FOF 投研标准”深度审计暴露的三大核心专业缺口，按照 **方向 1 → 方向 2 → 方向 3** 顺序、采用 **100% 纯客观结构化数据驱动**（零外部付费 LLM Key 依赖、零高频消息过拟合、全三端 Web/Windows/Android 对齐）完成落地：

1. **方向 1：盘中估值误差回检、归因诊断与动态自修复引擎** (`AGY2_FundAdvisory/valuation_calibration.py` + `valuation_engine.py` + `mobile/agy2-core`)
2. **方向 2：纯客观结构化多维投研因子升级** (`AGY2_FundAdvisory/structured_macro_fundamental.py` + `goal_driven_selector.py` + `build_daily_public_bundle.py` + `mobile/agy2-core`)
3. **方向 3：不可篡改公开纸面实盘追踪与用户收益三归因体系** (`AGY2_FundAdvisory/paper_trading_verifier.py` + `daily-market-data.yml` + `api_server.py` + `mobile/agy2-core` + WebUI)

---

## 2. 方向 1 设计：盘中估值每日对账、归因与自修复
- **宪法第二条严格遵守**：官方收盘净值（`is_official_nav == True`）与东财/天天官方盘中实时估值（`real_tiantian_live == True`）主值绝对不被篡改；误差校准结果以 `valuation_health` 独立维度展示，并对无官方估值的穿透估算自动生效。
- **60 交易日私有误差台账 (`data/valuation_error_ledger.json`)**：
  - 盘中记录 `(date, est_chg_pct, source, captured_at)`；
  - 盘后官方净值就绪后自动配对写入 `official_chg_pct`、`err_pct = official - est`、`abs_err`。
- **四类客观误差归因与可信度星级 (1~5★)**：
  - 统计近 20 配对日：`mae_pct`、`rmse_pct`、`mean_bias_pct`、OLS `scale_factor`、相关性 `corr`；
  - 归因分类：`HIGH_ACCURACY`（`MAE ≤ 0.20%`，5★）、`POSITION_DRIFT`（`corr ≥ 0.85` 且 `|scale - 1| ≥ 0.12`，仓位/Beta 漂移）、`STYLE_DRIFT`（`corr < 0.72` 且 `MAE > 0.35%`，季报重仓失效/风格漂移）、`QDII_FX_LAG`（海外时差与汇率错配）、`SYSTEMATIC_BIAS`（`|bias| ≥ 0.15%`，系统偏置/申赎摊薄）；
  - 输出动态自校准参考值 `calibrated_chg_pct = est * clamp(scale, 0.65, 1.25) + clamp(bias, -0.35, 0.35)`。

---

## 3. 方向 2 设计：纯客观宏观信用/外储/重仓盈利与事件排雷
- **三级高可用纯客观宏观信用与流动性快照 (`data/macro/macro_credit_fx_snapshot.json`)**：
  - 采集：中国 `M1/M2` 同比与剪刀差、`制造业 PMI`、`社会融资规模`、`中国外汇储备`、`中债10Y/美债10Y/利差`、`沪深300 PE/PB/ERP`、`沪深两融余额`、`USD/CNH` 与全市场 MA20 宽度；
  - 产出 `macro_credit_score (0~100)` 与结构化维度清单（零写死假数，断网回落本地快照并显式标 `is_fallback`）。
- **底层重仓基本面与客观事件排雷 (`data/processed/fund_fundamental_snapshot.json`)**：
  - 记录湖仓核心基金估值/股息特征、规模清盘警戒（`< 1 亿` / `< 0.5 亿`）、单日限购突变（`< 1000 元`）、近 90 天基金经理变更标记、前十大重仓股集合；
  - 接入 `goal_driven_selector.py`：选基综合打分引入基本面与稳定度修正（迷你基/近期换帅降权、低费高股息加分），并在候选精选阶段拦截前十大重仓股 Jaccard 重叠 `≥ 50%` 的同质主动权益基金。

---

## 4. 方向 3 设计：公开不可篡改纸面实盘与用户收益三归因
- **云端公开 C1~C5 纸面实盘账本 (`data/processed/public_paper_trading_ledger.json`)**：
  - 由 `daily-market-data.yml` 每日盘后自动驱动 `paper_trading_verifier.py` 更新（纳入 `data-latest` Release 公开分发）；
  - 严格执行防未来函数时间轴：基于上期锁定权重 × 当日官方收盘复权净值逐日 Mark-to-Market，月度/偏离 `≥ 8%` 低换手再平衡并真实扣费（申购 `0.12%` / 赎回 `0.50%`），公开 PK `沪深300全收益 (H00300)` 与 `股债50/50 (BENCHMARK_50_50)`；明确标记 `live_forward_days`（绝不将历史回测伪装成实盘外推）。
- **用户账本「收益三归因」**：
  - 严格会计恒等式：`market_beta_pct + selection_alpha_pct + timing_discipline_pct == total_return_pct`；
  - 同步统计历史冻结决策在 30/90/180 天后的真实事后胜率与超额表现。
