# Changelog

## [v2.9.8] - 2026-12-31

### 大白话一句话总结：把调仓页从“滚 3 屏才见清单”重做成首屏直达的两阶段执行台，并让定投/尾盘/目标对比口径全面对齐、加上防瞎砍权益的「效用门控」与防抱团硬红线
- **1. 调仓执行页动作优先三层重构（不再抓不到重点）**：
  - **大白话**：以前打开调仓页，顶部叠着巡检横幅、延时窗口按钮、资金缺口黄条、大段 6 维诊断和全是“已拦截”的 C→A 卡片，要滚整整 3 屏才看到真正该买卖的基金。现在把 15:00 交易时钟收进顶部紧凑主控卡，调仓页非紧急时不弹重复巡检横幅；首屏直接就是三页签工作台，默认停在「**今日执行清单**」，并分成**「先卖出回笼」→「再买入配置」**两段（每段标清笔数与金额小计，限购需拆单的买单直接在行内贴徽标），尾仓、维持不动和全拦截的 C→A 诊断默认折叠收起。
  - **技术细节**：重构 `web/src/pages/RebalancePage.tsx` 为 Layer 1 紧凑决策头 + Layer 2 无障碍三页签（`role="tablist"`，含键盘左右键/Home/End 导航）：`今日执行清单` / `深度诊断与劝诫` / `新钱定投 & 费率工具`；`ProactiveBriefingBanner.tsx` 在 `activeTab === 'rebalance' && !isUrgent` 时隐藏非紧急横幅（保留紧急 `pre_close ACTION_REQUIRED` 提醒）；底部保留单行陪伴条直达诊断页签。
- **2. 调仓决策升级：可执行落地权重测算 + 稳健低换手效用门控**：
  - **大白话**：以前“调仓后达标率”按理想目标算，哪怕上方资金缺口裁剪了买单也没反映进去；而且「稳健低换手」不看收益目标机械压权益，可能出现“底线只抬高一点点，却白白牺牲不少达标率还折腾十几笔交易”的倒挂。现在“调仓后”严格按**实际能执行落地的订单权重**测算；当原持仓极差底线已安全（`P05 >= 0%`）而机械降权明显拉低达标率时，系统会自动触发**效用门控**，暂缓核心降权，只做清尾仓与 C→A 省费的低摩擦维护，同时在界面如实标注取舍/警示并弱化「复制清单」强引导。
  - **技术细节**：`AGY2_FundAdvisory/api_server.py` 新增 `_compute_executable_post_weights`、`_build_maintenance_only_target_weights` 与 `_classify_goal_comparison_verdict`，为 `goal_comparison` 输出 `evaluation_basis: "executable_orders"`、`verdict`（`improved`/`maintenance_only`/`risk_tradeoff`/`degraded`/`neutral`）及 `utility_gate`；Android Rust 核心 `mobile/agy2-core/src/ledger_store.rs` 与前端 `web/src/api/client.ts`、`RebalancePage.tsx` 全链路同步契约。
- **3. 定投 / 尾盘全链路对齐、基金中文名解析与英文键清理**：
  - **大白话**：修掉三个很伤信任的体验 bug：① 上半页切到「对齐实验室方案」叫你卖某只基金，下半页「新钱定投」却还在叫你定投买它；② 定投表里偶发缺中文名、重复显示两遍 6 位基金代码；③ 诊断卡底部直接把内部英文变量名 `hybrid_covariance_prior_fill` 打印出来。
  - **技术细节**：扩展 `POST /api/v1/cashflow/plan`（`CashflowPlanRequest` 新增 9 项可选向后兼容字段）与 `GET /api/v1/trading/cutoff_brief`（透传 6 项可选参数），与 `api_v1_rebalance` 复用同一目标权重求解与归一化口径；新增纯本地基金中文名回退解析链 `_resolve_cashflow_fund_name`（零慢速网络依赖）；清理 `AGY2_FundAdvisory/account_diagnosis_engine.py` 中 `hybrid_covariance_prior_fill` 误入 `offline_degraded_items` 的问题并统一规范键 `macro_rates`，前端 `AccountDiagnosisCard.tsx` 补齐中文映射与去重过滤。
- **4. 防抱团单簇权重红线与每日流水线根治**：
  - **大白话**：修复了行情刷新后 `C5` 进攻方案偶发选中多只同类科技基金、突破 46% 单簇风控红线导致每日自动数据流水线失败的问题。
  - **技术细节**：`AGY2_FundAdvisory/goal_driven_selector.py` 护栏 6 升级为两级替换搜索（无全新权益簇时放宽至其它未满额非债风格簇）；`_enforce_exact_fund_bounds` 在 `sum(caps) < 1.02` 扩容时优先释放债基/黄金/未触顶簇空间，严禁把 `ai_semi_tech` 等非债风格簇顶破 `0.45 / 0.355` 硬上限。`Daily Public Market Data Pipeline` 已恢复全绿。

#### 工程改动索引
- 后端：`AGY2_FundAdvisory/{api_server,account_diagnosis_engine,goal_driven_selector}.py`、`docs/openapi_v1.json`、`AGY2_FundAdvisory/docs/openapi_v1.json`
- 安卓 Rust 核心：`mobile/agy2-core/src/ledger_store.rs`
- 前端：`web/src/api/client.ts`、`web/src/pages/RebalancePage.tsx`、`web/src/components/{AccountDiagnosisCard,ProactiveBriefingBanner}.tsx`
- 测试：`tests/{test_rebalance_audit_fixes,test_account_diagnosis_engine,test_phase3_desktop_tauri}.py`

## [v2.9.7] - 2026-12-29

### 大白话一句话总结：彻底脱离 LLM，用 6 大经典量化理论 + 8 大行为金融学状态机，给每个分账户和家庭总账户配齐「极致精准的诊断 + 洞察人心的双语域劝诫」，并实现 Python 与安卓 Rust 离线端双端同构
- **1. 拔除风险贡献算子（PCR）隐蔽退化坑，不再把纯债误判成高波动股基**：
  - **大白话**：以前算组合风险占比时，只要持仓里有任意 1 只基金缺历史收益数据，整套真实协方差矩阵就会被丢弃，改用“代码以 0/1/5 开头就当 18% 高波动股基”的粗暴兜底——把国内大部分纯债基金也算成了高风险股基。现在改成**分资产类混合协方差**：有实测数据的用真数据，缺数据的按纯债/短债/黄金/红利/科技等真实大类先验补齐，并如实标注数据覆盖率与分散化比率，绝不胡算。
  - **技术细节**：重构 `AGY2_FundAdvisory/portfolio_optimizer.py` 的 `calculate_portfolio_risk_contributions`（兼容原签名并新增可选 `asset_classes`），样本有效点 `>=5` 且方差 `>1e-12` 走样本协方差，缺失标的按资产类先验波动率 + 经验相关系数矩阵拼装并做对称化与 PSD 正定投影；所有分支补齐 `cov_coverage_pct`、`is_fallback`、`diversification_ratio`、`effective_n`、`vol_drag_annual_pct`，同时保持 `test_pcr_mathematical_sum_and_risk_guard` 完整通过。
- **2. 统一无 LLM 深度诊断引擎：分账户看得见家庭总盘子，总账户一键透视跨户假分散**：
  - **大白话**：以前首页、诊断、调仓、多账本总览各自说各的，而且多账本合并页只列数字不给诊断。现在全端接入统一的纯量化诊断引擎：
    - **分账户**不再只靠名字猜定位，而是按实际股债金/海外持仓与波动率客观归类，如果“叫稳健但买成激进”会直接点破「名实背离」；同时引入「家庭总盘子上下文」，在激进子户回撤时能告诉你它在总资产里仅占多少、安全垫还剩多少。
    - **总账户**合并算全盘风险预算、跨户重复基金与同基 A+C 双持每年白交的销售服务费，帮家庭资产从全局做减法。
  - **技术细节**：新建 `AGY2_FundAdvisory/consolidated_service.py`（抽离多账本合并逻辑、新增跨户 A+C 年化费率估算与只读轻量 `build_household_context`，严禁触碰 `_OVERVIEW_CACHE_LOCK` 或慢速 IO）；新建 `AGY2_FundAdvisory/account_diagnosis_engine.py`（汇聚宏观估值、MPT 风险平价、技术拥挤、穿透排雷与微观摩擦、极端尾部与修复周期、数据透明度与实证背书 6 维证据，通过 4 级冲突仲裁只展开 Top 2 核心矛盾）；清除 `rebalance_narrative.py` 中的静默利率兜底（`1.54`/`4.50`）与 7 只硬编码债基白名单，并同步接入 `/api/v1/overview`、`/api/v1/rebalance`、`/api/v1/ledgers/consolidated` 与双份 `openapi_v1.json`。
- **3. 洞察人心但不灌鸡汤：8 大行为金融学状态机 + 个人数据锚点 + 双语域自适应**：
  - **大白话**：系统不再随机弹千人一面的静态鸡汤，而是根据你的真实盈亏、持有天数、集中度和市场位置，识别你此刻最容易踩的心理陷阱（如深亏地板恐慌、回本执念、追高 FOMO、未满 7 天频繁动念、QDII 跨时区焦虑等），把你自己的真实数字嵌进四段式劝诫（共情接住 → 数据破执 → 最小纪律 → 生活温度）。并且**同时做好两种语气**：深亏/锁仓焦虑时自动切「深度情绪缓冲」，常态/超买/调仓时自动切「80% 冷静剖析 + 20% 温和点睛」，你也可以随时在卡片上一键手动切换或关闭。
  - **技术细节**：新增共享规则模板 `AGY2_FundAdvisory/advisory_rules_v1.json`（含 8 大行为状态机阈值、4 级冲突优先级及每状态双语域 `rational`/`empathic` 四段式槽位模板，按 `hash(trade_date, ledger_id, state)` 当日确定性稳定、跨日防重复）；前端新增 `CareToneMode = 'auto' | 'rational' | 'empathic'` 持久化与 `web/src/components/AccountDiagnosisCard.tsx`，接入 `HoldingsPage.tsx`（分户与合并总览）及 `RebalancePage.tsx`。
- **4. Android Rust 离线核心双端同构（零紧凑包格式破坏）**：
  - **大白话**：手机端断网离线时，也能享受同一套精准量化诊断与双语域劝诫，而且不需要重新折腾数据包格式；对于离线包里没有的前十大重仓股与基金经理任期，系统会坦诚标注离线略过，绝不编数。
  - **技术细节**：新增 `mobile/agy2-core/src/advisory_diagnosis.rs` 通过 `include_str!` 编译期嵌入同一份 `advisory_rules_v1.json`，复用 `CompactLakehouse` 现有 `nav_f32`/`FundMeta`/`MacroSnapshot` 实现混合协方差 PCR/DR、客观聚类、8 大行为状态机与双语域 NLG，在 `router.rs`（`/api/v1/overview`）与 `ledger_store.rs`（`rebalance` / `consolidated`）挂载并显式标注 `offline_degraded_items`。

#### 工程改动索引
- 后端与共享规则：`AGY2_FundAdvisory/{advisory_rules_v1.json,account_diagnosis_engine.py,consolidated_service.py,portfolio_optimizer.py,rebalance_narrative.py,api_server.py}`、`docs/openapi_v1.json`、`AGY2_FundAdvisory/docs/openapi_v1.json`
- 安卓 Rust 核心：`mobile/agy2-core/src/{advisory_diagnosis,lib,router,ledger_store}.rs`
- 前端：`web/src/components/AccountDiagnosisCard.tsx`、`web/src/api/client.ts`、`web/src/utils/humanisticCare.ts`、`web/src/pages/{HoldingsPage,RebalancePage}.tsx`
- 门禁与测试：`tests/test_account_diagnosis_engine.py`、`.github/workflows/ci-quality-gate.yml`

## [v2.9.6] - 2026-12-29

### 大白话一句话总结：修掉调仓清单「先买后卖」、资金池微小超买、单一押注二级债基、高风险/海外专户被强灌国内债基和 C→A 假 1 折费率 5 大隐患，并给每个账户配上「四维投顾文字研判 + 操作情境人文关怀语录」
- **1. 资金闭环更严、清单严格「先卖后买」（不再出现钱还没卖出来就叫你先买）**：
  - **大白话**：以前调仓遇到 ¥1~¥10 的微小资金差额会被裁剪阈值漏过去，导致提示“资金不平衡”；而且买卖单按金额排序，常常把大额买单排在卖单前面。现在只要超买超过 ¥1 就会自动对齐资金池，且全局清单强制把**所有卖出/转出排在所有买入/转入之前**，并在末尾独立分段附上操作寄语。
  - **技术细节**：消除 `AGY2_FundAdvisory/strategy_bridge.py` 资金裁剪外层 `funding_gap > 10.0` 与内层 `<= 1.0` 判定之间的 `(¥1.00, ¥10.00]` 死区；统一 `strategy_bridge.py`、`api_server.py` 与 `mobile/agy2-core/src/ledger_store.rs` 全局 `SELL` 先于 `BUY` 排序；修复 `api_server.py` `_clean_text` 仅压缩水平空白保留 `\n\n` 段落换行；前端 `RebalancePage.tsx` 放宽至 `funding_gap > 1` 显式展示资金提示。
- **2. 补债不再全押同一只二级债基，改用「中短债 + 利率纯债」双核分散**：
  - **大白话**：以前只要账户缺固收，系统不管三七二十一全推同一只带股票仓位的二级债基（`002351`），多账户叠加容易买成单基重仓。现在会自动从湖仓挑出**开放申购、无限额、无锁定期的 A 类纯债与中短债**做双核分散，既真防震又好进出。
  - **技术细节**：清理 `AGY2_FundAdvisory/api_server.py` 全部硬编码 `"002351"` 及 `/api/v1/rebalance/execute` 漏传 `pm`/`tier` 的调用点，修正二级债基品类误标；新增 `select_diversified_bond_anchors` 动态校验湖仓与 `fund_trading_rules.parquet`（剔除暂停申购、限大额与持有期锁定标的）；Android Rust `ledger_store.rs` 同步补齐 `existing_bond` 锁定期与 `is_purchase_allowed` 校验及双核补债。
- **3. 尊重专户定位：高风险 / 纯海外 / 主题专户不再被无条件硬塞国内债基**：
  - **大白话**：如果你专门建了一个纯海外专户或高弹性 AI/科技专户，在 `C4/C5` 高风险档位下，单只基金占比过高时系统现在优先在账户内其他未超配同类标的中做分散，不再硬把海外/科技卖出的钱全灌进国内债基。
  - **技术细节**：优化 `api_server.py` `_target_weights_for_ledger` 的 `single_cap` 释放资金流向，识别高档位（`C4/C5`）及纯海外/QDII 专户（核心持仓海外占比 ≥70% 且无债基）避免无条件向国内债基倾倒；Rust `LedgerRecord` 补齐 `default_tier` 字段并对齐契约。
- **4. C→A 换仓改用真实费率精算，专治“看似省费、实则 3 年回不了本”的坑**：
  - **大白话**：以前 C 转 A 默认按 1 折（0.12%）估算申购费，容易把实际根本没打折（收 1.50%、要 45 个月才回本）的 A 类基金放行出来；同时银行渠道经常不打 1 折。现在系统会读取每只基金的真实交易规则，回本超过 12 个月自动拦截，并明确提醒银行渠道非 1 折费率及 T+1~T+3 在途踏空风险。
  - **技术细节**：`strategy_bridge.py` `detect_c_to_a_opportunities` 接入 `data/master/fund_trading_rules.parquet` 真实 `discount_purchase_fee_pct` 与销售服务费精算回本周期（`>12` 个月自动拦截），同步修复 `RebalancePage.tsx` 未读取后端 `loss_caution_tip` / `auto_switch_blocked_reason` 的字段映射 Bug。
- **5. 新增四维投顾文字分析建议 + 操作情境人文关怀语录**：
  - **大白话**：调仓页面不再只有冷冰冰的买卖金额，现在每个账户都会自动生成一段讲人话、有数据支撑的四维研判（宏观利率、量化风控、费率侦测、消息与尾盘纪律），并针对你这次是在止盈、省费换仓还是浮亏降险，附上一句真诚克制的人文关怀寄语。
  - **技术细节**：新增 `AGY2_FundAdvisory/rebalance_narrative.py` 并在 `/api/v1/rebalance` 返回 `advisory_narrative`（含本地沪深 300 异常 PE/ERP 口径防呆降权，杜绝自相矛盾）与 `operation_care_quote`（止盈降超配 / C转A省费 / 浮亏降险 / 扫尾轻装 / 量力而行 / 安心持有）；前端 `client.ts`、`humanisticCare.ts` 与 `RebalancePage.tsx` 完整接入并同步两份 `openapi_v1.json`。

#### 工程改动索引
- 后端与叙事：`AGY2_FundAdvisory/{rebalance_narrative,strategy_bridge,api_server}.py`、`docs/openapi_v1.json`、`AGY2_FundAdvisory/docs/openapi_v1.json`
- 安卓 Rust 核心：`mobile/agy2-core/src/{ledger_store,router}.rs`
- 前端：`web/src/api/client.ts`、`web/src/utils/humanisticCare.ts`、`web/src/pages/RebalancePage.tsx`
- 门禁与测试：`tests/test_rebalance_audit_fixes.py`、`.github/workflows/ci-quality-gate.yml`

## [v2.9.5] - 2026-12-28

### 大白话一句话总结：彻底根治实盘持仓湖仓覆盖率偏低（7.7% → 100%）与截图导入默认未满7天导致的「0卖/0买」卡死体验，全链路打通批量持有天数校准与本地持仓扩展净值库
- **1. 实盘持仓历史净值覆盖率彻底根治（零污染公开仓）**：
  - 新增本地私有持仓扩展湖仓 `AGY2_FundAdvisory/user_holdings_lakehouse.py`，自动并发拉取用户实盘持仓在东财 `pingzhongdata` 的真实历史累计复权净值（`Data_ACWorthTrend`，空时回退 `Data_netWorthTrend`），严格禁用 `bfill()`（仅在真实首日之后对小缺口做 `ffill(limit=5)`），原子落盘至 `.gitignore` 严格隔离的 `data/processed/user_holdings_nav_matrix.parquet` 与 `user_holdings_nav_meta.json`，绝不污染公开 269 只精英基准种子。
  - 全链路统一接入 `load_unified_nav_matrix` / `get_unified_nav_coverage`：`private_advice_auditor.py`（`T+1/T+5/T+20` 官方净值归因与 `dim_b_prediction_boundary` 同时诚实披露「统一历史净值覆盖率」与「269 精英池重合率」）、`portfolio_manager.py`（双轨 Beta 计算）、`strategy_bridge.py`（覆盖率与自定义回测）、`advisory_engine.py`（ActiveRiskSentry 60日高点回撤实算）与 `scripts/run_daily_forward_tracker.py`（NAS 每日 06:30 定时任务自动先补齐实盘持仓历史净值，再留存私有快照）。
  - 新增 `POST /api/v1/lakehouse/sync_holdings_nav` 一键补齐接口，并在 OCR 批量导入提交成功后后台非阻塞自动补齐。
- **2. 持有天数校准全链路体验升级（Python + Android Rust + React Web 三端同步）**：
  - 解决截图不含买入日期导致导入默认 `<7天` 触发大面积 7 天免罚拦截、进而引发资金闭环裁剪「0 卖 / 0 买」的体验断链。
  - 新增原子批量校准服务 `AGY2_FundAdvisory/holding_age_service.py` 与双端接口 `POST /api/v1/holdings/bulk_holding_days`（Python FastAPI 与 `mobile/agy2-core` Rust 核心完全对齐）：支持单户 / 全部实盘户 / 仅校准 `<7天` 占位项、按天数（`0..36500`）或确认买入日校准，写前自动生成不可变冷备快照，严格零改动份额/市值/成本/浮盈，并即时失效概览缓存。
  - 修复导入链路（`import/commit`、`commit_batch_accounts`、`holdings/reconcile`）确保 `default_holding_days` 预设与单行自定义天数不被回落覆盖；在 `/api/v1/overview`（`data_health`）与 `/api/v1/rebalance`（`holding_age_advisory`）透出占位锁仓诊断。
  - 前端新增 `BulkHoldingDaysModal.tsx`（桌面+移动端底部抽屉，`1天 / 30天 / 180天 / 365天` 预设 + 自定义天数/日期双向联动 + 默认安全范围「仅校准未满7天标的」）；升级 `DataCenterModal.tsx` 导入预设条，并在 `HoldingsPage.tsx`、`RebalancePage.tsx` 与 `PrivateFourDimAuditCard.tsx` 补齐上下文引导卡与一键补齐持仓历史净值按钮。

#### 工程改动索引
- 后端与数据湖：`AGY2_FundAdvisory/{user_holdings_lakehouse,holding_age_service,api_server,private_advice_auditor,portfolio_manager,strategy_bridge,advisory_engine}.py`、`scripts/run_daily_forward_tracker.py`、`.gitignore`
- 前端：`web/src/api/client.ts`、`web/src/components/{BulkHoldingDaysModal,DataCenterModal,PrivateFourDimAuditCard}.tsx`、`web/src/pages/{HoldingsPage,RebalancePage}.tsx`
- 安卓 Rust 核心：`mobile/agy2-core/src/{ledger_store,router,lib}.rs`
- 测试与门禁：`tests/test_v295_user_holdings_lakehouse.py`、`tests/test_v295_holding_age_ux_and_api.py`、`.github/workflows/ci-quality-gate.yml`

## [v2.9.4] - 2026-12-25

### 大白话一句话总结：用真实实盘持仓视角跑通四轮根治——修掉错码/无源买单/卖空踏空/假安全垫/假蓝灯，离线 OCR 批量提速与准确率升至 100%，并补齐私有四维回检闭环与安卓 Rust 同步
- **1. 第一批（P0 止血 — 让“建议不再误导”）**：
  - 全量对照 `fund_catalog.parquet` 根治 `CORE_STRATEGY_POOL`、`EXTENDED_FUND_CATALOG`、`UNIVERSE_18_CHAMPION_POOL`、`RADAR_SECTOR_CATALOG` 与别名表错码/错名/错限购（移除 `FundHolding.__post_init__` 强改 `017436` 官方名毒代码；修正 `001071->017641`、`017436`、`040046`、`006075`、`270042`、`000086`、`091010->007801`、`002352->017420`、`000087`、`013035->013332`、`001053->006382`、`000058`、`001015`、`011860`、`008888`）。
  - 资产分类二级路由（`lookthrough_analyzer.py`）：懒加载 `fund_catalog.parquet` 与精英湖仓，区分 `固收+/稳健FOF`、`多元均衡FOF`、`资源商品周期`、`港股价值均衡` 与 `主动权益/均衡混合`，严禁稳健 FOF、纯债、商品落入 `核心蓝筹`；`_target_weights_for_ledger` 按真实权益敞口折算。
  - 修复 `six_dim alpha_score` DuckDB 方括号 SQL 语法错误（`[综合评分]` -> `"综合评分"`），缺数 fallback 从虚高 `88/90/88` 降至保守中性分 `55/60/55` 并标 `data_incomplete: true`。
  - 资金闭环硬校验与诚实降级：`generate_ai_rebalance_orders` 输出 `funding_summary` 并拦截/裁剪无源买单；`/api/v1/import/commit` 与 `DataCenterModal` 新增「存量老持仓默认已满 30 天免 7 天罚息」选项；`/api/v1/overview` 联合校验 `lakehouse_latest_date` 防止 `is_live_tail_stitched` 掩盖滞后数据；`SEVERE_BEAR` 下禁止仅因短线 `bias_20 > 1.2` 输出“进攻信号明朗”。
  - 云端 `data-latest` 防假绿：`market_lakehouse.py` 增加 3 次退避重试、`total_datas_rows / max_pdate_seen / batch_errors` 诊断与 `pingzhongdata` 并发兜底；`build_daily_public_bundle.py` 修复 `freshness_report` 自比假绿并在 `partial + appended_days==0 + nav_latest < am_latest` 时直接报错阻断；`daily-market-data.yml` 避免无实质变更时重复提交 `oos-ledger`；`run_daily_forward_tracker.py` 增补 `hs300_point_source`。
- **2. 第二批（离线 OCR 去重提速、多图分账、风控与调仓体验）**：
  - `ocr_importer.py` 新增 `deduplicate_ocr_boxes`（按切片 `y_offset` 重叠带 + x-IoU + 边缘完整度优选）、`normalize_ocr_number_str` 与 `collapse_duplicate_line_tokens`；移除宽泛 `ALIAS_MAP` 劫持与静默吞单，改用进程级 `_FundCatalogIndex`（6 位精确码 + 去标点精确 + bigram 倒排召回 + 份额强约束）；新增总计/黄金/专项/活期/转入中拦截、账户头/活期/在途提取、`sum_check_diff` 强校验告警与 `parse_screenshot_ocr_detailed` / `parse_batch_screenshots_ocr`。
  - `multi_ledger_manager.py` 移除按「测试」名称 45s 静默物理删账逻辑（仅清 `is_ephemeral_test: true`），消除只读 `GET` 无谓重写 `ledgers_index.json` 的副作用。
  - 新增 `POST /api/v1/import/ocr_batch`、`POST /api/v1/import/commit_batch_accounts` 与只读跨账本聚合 `GET /api/v1/ledgers/consolidated`（兼容 QDII `A人民币/C人民币` 双持识别）；前端 `DataCenterModal` 支持多图上传、分组核对、改金额联动重算 `shares/cost_price`、A/C 徽标、低置信度 Top-3 候选切换与手动搜索反算；`HoldingsPage` 新增「多账本合并总览」。
  - `portfolio_manager.py` 新增双轨 Beta 算子（`hs300_beta` vs `cross_market_beta`）；浮亏态严格置 `floating_profit_cushion = 0.0` 并禁止把未来票息粉饰为浮盈垫；`save_state()` `cost_price` 精度提至 8 位并保留精确 `cost_basis`；通用化 `tail_sweep` 与同基 C→A 检测，`locked_holdings_summary` 统计封闭持有期基金。
- **3. 第三批（私有真实持仓四维回检闭环）**：
  - `.gitignore` 强隔离 `data/private_audit/` 与 `AGY2_FundAdvisory/data/private_audit/`。
  - 新增 `AGY2_FundAdvisory/private_advice_auditor.py`：以 SHA256 防篡改哈希链记录每日建议快照（含 `VERIFIED / DEGRADED` 质量门禁隔离），支持非湖仓基金断更窗口按需回补真实官方历史净值并做 `T+1 / T+5 / T+20` 扣费归因。
  - 修复 `shadow_portfolio_tracker.py` 同分母口径（统一 T0 总权益 `E0`）、占位净值（`nav=1.0, shares=mv`）自愈校准与外部出入金剥离（改良 Dietz，`cashflow_adjusted: true`）。
  - 修复 `run_daily_forward_tracker.py` 私有审计漏传 `fund_nav_snapshot` 断链，`--record-private-ledgers` 实拉全量盘后净值并使用真实平滑目标权重；Windows/NAS 全部 3 个调度脚本接通 `--record-private-ledgers`。
  - 新增 `GET /api/v1/audit/private_verdict`、`POST /api/v1/audit/private_snapshot` 与前端 `PrivateFourDimAuditCard.tsx`。
- **4. 第四批（买方交易安全硬闸门、哨兵重写、前端全透出与 Android Rust 同步）**：
  - `c_replace` 4 道硬闸门：统一拦截暂停申购、极严限购、QDII/港股通、最短持有期封闭基金、迷你清盘基与深度浮亏/长回本周期进入自动 `PRIORITY_1_SWITCH`；BUY 被拦强制联动回退对应 SELL 为 `HOLD`；禁止 `need_renorm` 缩水；按 1 折补差费率诚实核算 `est_fee` 并附原价参考。
  - 普通 `SELL` 补齐封闭锁定期拦截；`tail_sweep` 诚实计算 `<180d` A 类 / `<30d` C 类赎回费并确保 `total_redemption_fee` 与明细严格相等；`full_market_solved` 新增同指数防空转。
  - 根治 `build_custom_portfolio_backtest` 的 `H00300` 静默代理黑洞，按 `classify_fund_asset_class` 映射大类代理并在 `evaluate_goal_achievement` 显式透出 `lakehouse_weight_pct` / `proxy_fallback_ratio_pct` / `proxy_extrapolated_warning`。
  - 重写 `ActiveRiskSentry`：接入锁定期、真实权益占比折算、禁止浮亏个基/滞后赛道喊超买止盈、未锁汇 QDII 改为双向汇率风险提示、补齐主题集中度与科技集群回撤预警；`evaluate_dynamic_correlation_mutation` 感知真实持仓集群共振；`generate_zero_start_blueprint` 长期宽基底仓改推 A 类。
  - 对齐 `PrivateFourDimAuditCard.tsx` 全部 5 处字段与枚举；在 `TopBar`、`HoldingsPage`、`RebalancePage` 完整透出降级原因、双轨 Beta、浮亏安全垫、锁定期、C→A 机会与代理外推警告；同步 `mobile/agy2-core` 新增 `GET /api/v1/ledgers/consolidated` 及基础分类/锁定期/资金闭环/新鲜度字段（`cargo test --release` 14/14 PASS）。

#### 工程改动索引
- 核心与量化：`AGY2_FundAdvisory/{domain_models,lookthrough_analyzer,strategy_bridge,goal_driven_selector,advisory_engine,portfolio_manager,portfolio_optimizer,valuation_engine,data_loader,market_lakehouse,ocr_importer,multi_ledger_manager,shadow_portfolio_tracker,private_advice_auditor,api_server,forward_audit_logger,paper_trading_verifier,remote_bundle_sync}.py`
- 前端与契约：`web/src/api/client.ts`、`web/src/components/{TopBar,DataCenterModal,PrivateFourDimAuditCard}.tsx`、`web/src/pages/{HoldingsPage,RebalancePage}.tsx`、`docs/openapi_v1.json`、`AGY2_FundAdvisory/docs/openapi_v1.json`
- 移动端与脚本：`mobile/agy2-core/src/{router,ledger_store,live_net,news_feed,quant_engine}.rs`、`scripts/{build_daily_public_bundle,run_daily_forward_tracker}.py`、`scripts/{install_windows_forward_tracker.ps1,install_nas_forward_tracker_cron.sh,launch_forward_tracker_silent.vbs}`
- 门禁与配置：`.gitignore`、`.github/workflows/{ci-quality-gate,daily-market-data}.yml`、`tests/test_v294_*.py`（9 个新套件）

## [v2.9.3] - 2026-12-24

### 大白话一句话总结：全面修补安全鉴权、构建瘦身、数据库连接泄漏、原子写盘、前端产物体积与版本/配置漂移（不改选基逻辑与历史账本）
- **1. 修好 Docker 探针与 Token 鉴权打架、收紧公网 Host 门禁**：
  - `Dockerfile` 的 `HEALTHCHECK` 改为请求免鉴权探针 `/api/v1/health`，保持 `/api/v1/lakehouse/status` 受 `AGY2_AUTH_TOKEN` 保护，避免启用 Token 后容器误判 `unhealthy`。
  - `api_server.py` 将 `_ALLOWED_LAN_HOST_RE` 升级为 `ipaddress` 严格 RFC1918 IPv4 校验（拦截 `999.999.999.999` 等非法八位组），并**彻底拒绝裸 `AGY2_ALLOWED_HOSTS=*`**；`docker-compose.yml` 显式透传 `AGY2_AUTH_TOKEN`。
- **2. 构建上下文瘦身与 Git 卫生加固**：
  - `.dockerignore` 排除 `desktop/`、`mobile/`、`build/`、`李大霄/`、`src/`、`wind_cli.py` 与非种子 `data/processed/*`（仅白名单放行 4 个种子文件），构建上下文从 `>12 GB` 降至 `<50 MB`。
  - `.gitignore` 屏蔽 27 个依赖未追踪 `src/` 或 `wind_cli.py` 的本地测试（防止误 `git add -A` 打断 CI）；`strategy_bridge.py` 补齐 `tier_base_backtests.pkl` 原子回写后执行 `git rm --cached` 移出仓库追踪。
- **3. 根治 DuckDB/SQLite 句柄泄漏、并发临时文件竞争与公共工具重复**：
  - `lookthrough_analyzer.py` 合并为单次 `with duckdb.connect(..., read_only=True)` 并为循环外复用/关闭，北向资金均值增加短 TTL 缓存，前导 `%` 模糊 `LIKE` 改为规范化等值 `IN (?, ?)`，异常回退显式记录日志与 `score_fallbacks`/`is_fallback`。
  - 新增 `AGY2_FundAdvisory/sqlite_utils.py` 统一启用 `WAL`、`busy_timeout=5000` 与 `sqlite_session` 上下文，幂等补齐 `portfolio_state.db` / `evolution.db` 7 个高频二级索引（不改动四大 SHA256 只读裁判文件）。
  - `runtime_paths.py` 新增 `atomic_write_text`/`atomic_write_json`（同目录 `NamedTemporaryFile` + `os.replace`）与 `DEFAULT_HTTP_USER_AGENT`、`call_with_timeout`；替换 9 处固定 `.json.tmp` 写盘，为全部 6 处 `ak.*` 调用补齐硬超时保护；统一 `_safe_float`/`safe_parse_float` 至 `domain_models.py`；将 `valuation_engine.fetch_batch_realtime_indices` 改为委托 `data_loader`；解除 `data_loader <-> portfolio_manager` 双向循环依赖。
- **4. 前端体积直降 ~40% 与配置/版本全端对齐**：
  - `EChartBox.tsx` 改用 `echarts/core` 按需引入 4 种实际图型，`App.tsx` 为 4 个子页面与 `DataCenterModal` 启用 `React.lazy`/`Suspense`；实测 `echarts` chunk 从 **`1012.0 KB` → `532.1 KB` (-47.4%)**，`index` 入口从 **`662.9 KB` → `431.5 KB` (-34.9%)**。
  - 删除重复 `pytest.ini`，移除 `requirements-api.txt` 中全仓零导入的 `orjson`，将 `pytest` 迁出 `requirements.txt`（保留于 `requirements-dev.txt` 与 `pyproject.toml` `dev` 可选依赖），移除指向已冻结/不存在 `app_gui:main` 的入口声明；全端及 `pyproject.toml`、两份 `openapi_v1.json` 统一同步至 **`2.9.3`**。

#### 工程改动索引
- 安全与构建：`Dockerfile`、`.dockerignore`、`.gitignore`、`docker-compose.yml`、`AGY2_FundAdvisory/api_server.py`
- 数据层与公共基建：`AGY2_FundAdvisory/sqlite_utils.py`、`AGY2_FundAdvisory/runtime_paths.py`、`AGY2_FundAdvisory/domain_models.py`、`AGY2_FundAdvisory/lookthrough_analyzer.py`、`AGY2_FundAdvisory/portfolio_manager.py`、`AGY2_FundAdvisory/valuation_engine.py`、`AGY2_FundAdvisory/strategy_bridge.py`、`AGY2_FundAdvisory/data_loader.py`、`AGY2_FundAdvisory/cache_manager.py`、`AGY2_FundAdvisory/market_screener.py`、`AGY2_FundAdvisory/market_lakehouse.py`、`AGY2_FundAdvisory/fund_detail_service.py`、`AGY2_FundAdvisory/advisory_engine.py`、`AGY2_FundAdvisory/briefing_engine.py`、`AGY2_FundAdvisory/paper_trading_verifier.py`、`AGY2_FundAdvisory/phase2_workflow_engine.py`、`AGY2_FundAdvisory/structured_macro_fundamental.py`、`AGY2_FundAdvisory/valuation_calibration.py`、`AGY2_FundAdvisory/goal_driven_selector.py`
- 前端与依赖：`web/src/components/EChartBox.tsx`、`web/src/App.tsx`、`web/vite.config.ts`、`pyproject.toml`、`requirements.txt`、`requirements-api.txt`、`docs/openapi_v1.json`、`AGY2_FundAdvisory/docs/openapi_v1.json`
- 回归门禁：`tests/test_v272_security_and_native_bridge.py`、`tests/test_v293_audit_remediation.py`、`.github/workflows/ci-quality-gate.yml`

## [v2.9.2] - 2026-12-23

### 大白话一句话总结：把前瞻实盘“验真尺子”彻底校准（基准滞后归零、冻结指数自动级联回填、十维评分恢复真值、QDII 延迟净值无损补齐、置信区间不再退化）
- **1. NAS 定时不再“抢跑扑空”，本地兜底同步刷齐基准指数（`4cad642`）**：
  - 以前 NAS 每晚 22:00 触发，比云端 GitHub Actions（22:15 主窗，队列常排到凌晨 3 点）还早 15 分钟，导致每天走本地兜底；偏偏兜底只刷了基金净值、漏了基准指数矩阵，使三大基准同日相除恒等于 `0.00%`。
  - 现在 `scripts/install_nas_forward_tracker_cron.sh` 默认改为 **`30 6 * * 2-6`**（周二至周六 06:30 CST）；`_local_fallback_sync()` 补齐调用 `DataLoader().sync_latest_market_data()` 同步更新 `aligned_matrix_total_return.parquet`，并在 `_compute_three_benchmarks()` 新增 `benchmark_stale` / `bench_degraded` 显式标注。
- **2. 治好纯债基准 `930609` 与标普 `SPX_CNY` “占位一次就永久冻结”（`14851bb`, `3a1abcd`）**：
  - `data_loader.py` 的 `sync_latest_market_data()` 新增末尾 5 个交易日冻结行自动检测与级联回填：`cs_symbols` 补拉真实收盘价，`SPX_CNY` 改用 `513500` ETF 历史日收益跨日回填，并按循环前快照 `orig_spx` 判定原始冻结段支持连续多日级联修复，同步重算 `BENCHMARK_30_70` / `BENCHMARK_50_50`。
  - `scripts/run_daily_forward_tracker.py` 在 `930609` 精确为 `0.0%` 且 `H11009` 存在真实变动时自动回退至 `H11009`，显式落账 `bond_source: "H11009_fallback"` 与 `bond_stale: true`（`2026-12-22` 云端公证记录已实测触发，产出真实债基日收益 `+0.0357%`）。
- **3. 修复十维市场评分 `ten_dim_score` 恒为 `0.0` 的取键错位（`14851bb`）**：
  - `compute_ten_dimension_votes()` 将总分放在 `summary.total_score` 下，旧记账脚本读错字段名导致静默记录 `0.0`。现已修正为优先读取 `tdv["summary"]["total_score"]`（缺失记 `None`）；`2026-12-22` 云端记录已恢复真值 **`73.0`**。
- **4. QDII 延迟公布净值无损跨日补齐，不再把“0 次调仓”误报成调仓亏损（`14851bb`, `3a1abcd`）**：
  - `paper_trading_verifier.py` 的 `_advance_portfolio_one_day()` 新增持久化 `last_known_navs` 状态，按“当日可用净值 / 上次已入账真实净值 - 1”一次性无损补齐 T+1 回填段收益（新结转份额按标准首日计价，零篡改历史净值或哈希链）。
  - `scripts/generate_live_verdict_report.py` 在 `rebalance_count == 0` 且 `cumulative_fee_pct == 0` 时严格将调仓净贡献记为 `+0.00%`，历史回填时差单独落入 `nav_backfill_drift_pct` 并在报告附注透明说明。
- **5. 收紧 90% 置信区间展示门槛，杜绝刚满 5 个收益日退化成单点（`c4ab728`）**：
  - `compute_block_bootstrap_excess_ci()` 最小样本数由 `n < 5` 提升至 `n < max(10, 2 * block_size)`（默认满 10 个日收益日再展示 CI90），避免单块循环排列导致上下界相同；占位文案同步更新为 `样本<10日待累积`。

#### 工程改动索引
- 基准回填与前向追踪：`AGY2_FundAdvisory/data_loader.py`、`AGY2_FundAdvisory/paper_trading_verifier.py`、`scripts/run_daily_forward_tracker.py`、`scripts/generate_live_verdict_report.py`、`scripts/install_nas_forward_tracker_cron.sh`
- 回归门禁：`tests/test_v291_tier_duty_and_live_verdict.py`（新增 `benchmark_stale`、`930609 -> H11009` 回退、`ten_dim_score` 取键、`QDII` telescoping 补齐、CI90 非退化门槛校验）

## [v2.9.1] - 2026-12-17

### 大白话一句话总结：让 C1～C5 每一档都各司其职（低风险守死回撤、高风险不再满仓红利和资源），并上线“长期实盘到底帮没帮用户赚钱”的自动验真报告系统
- **1. 彻底治好“选了高风险 C5，却给你配一堆红利和煤炭自然资源”的跑偏问题**：
  - 以前在 C4/C5 高风险档下，算法既没有把“有色/煤炭/自然资源”从科技成长里分出来，又在股债性价比（ERP）加分里把正负号写反了，导致 C3～C5 的样本外年化收益全部卡在 10% 附近拉不开差距，甚至 C5 满屏红利低波和自然资源。
  - 现在把周期资源单拆为 `cyclical_resource` 独立风格簇（Python 与手机端 Rust 同步对齐），纠正了 ERP 宏观加分方向，并给 C4/C5 配齐成长/中小盘指增进攻引擎、限制单只红利/周期与低限额 QDII 占比。实测全市场低费指数池（`index_only`）严格样本外年化收益重新恢复单调阶梯：**C1 4.06% → C2 5.34% → C3 9.45% → C4 10.96% → C5 13.91%**（原 C5 截图场景已自动切换为沪深300/中证500/中证1000 指增 + 纯债，0% 红利、0% 自然资源）。
- **2. 补齐 C1/C2 稳健档的“真实防线”，不再被高波动股票基偷渡击穿回撤红线**：
  - 以前权重归一化里定义了股票上限 `eq_max` 却没真正执行，且单基回撤兜底循环里没有拦住高波动主动股基，导致全市场模式下 C1 最大回撤冲到 `-6.78%`（超 `-5%` 红线）、C2 冲到 `-16.06%`（超 `-10%` 红线）。
  - 现在强制落地五档权益上限与纯债底仓下限，并在主循环与兜底循环双重封堵高回撤权益基进入 C1/C2。实测全市场回撤全面回落红线以内：**C1 `-2.65%`、C2 `-9.47%`、C3 `-17.95%`、C5 `-33.70%`**。
- **3. 上线“长期实盘到底帮没帮用户赚钱”的自动收集与独立评估报告系统**：
  - 以前每日自动跟踪时 C1～C5 全用同一个 10%/1 年默认参数，且 20 个交易日冷却期会被新建议漂移直接绕过，也没有把每日执行情况汇总成能看懂的“赚钱体检报告”。
  - 现在云端 GitHub Actions 与 NAS 每日定时任务会按 **C1～C5 五档专属目标与模型**（使用实时因果 5 年窗口 `live_forward_only=True`、严格不泄漏测试隔离）、真实 20 日冷却与 7 天锁仓扣费规则记录前向净值，并自动记录风险匹配基准、实时申购限额可执行性、回撤水下天数与大脑择时信号；同时由独立脚本 `scripts/generate_live_verdict_report.py` 每日自动生成带 SHA256 链核验的 **`live_verdict_report.md` / `.json`**，直接回答：有没有跑赢同风险基准、调仓动作相比“躺平不动（Buy-and-Hold）”是正贡献还是白交手续费、有没有击穿回撤红线、样本天数是否足够下结论。

#### 工程改动索引
- 五档各司其职与算法校准：`AGY2_FundAdvisory/portfolio_optimizer.py`、`AGY2_FundAdvisory/goal_driven_selector.py`、`mobile/agy2-core/src/quant_engine.rs`、`web/src/pages/QuantLabPage.tsx`
- 长期实盘跟踪与盈利验真：`AGY2_FundAdvisory/paper_trading_verifier.py`、`AGY2_FundAdvisory/market_lakehouse.py`、`AGY2_FundAdvisory/forward_audit_logger.py`、`scripts/run_daily_forward_tracker.py`、`scripts/generate_live_verdict_report.py`、`Dockerfile`
- CI 与自动化工作流：`.github/workflows/daily-market-data.yml`、`.github/workflows/ci-quality-gate.yml`、`tests/test_v291_tier_duty_and_live_verdict.py`

## [v2.9.0] - 2026-12-16

### 大白话一句话总结：挤干所有“事后选美”和脏数据水分、修好手机端 77.7% 分类错位，并装上关机也能自己记账的“不可篡改前向黑匣子”
- **1. 给历史数据装上“安检闸机”，脏数据再也混不进来**：
  - 以前抓出过三颗隐藏很深的脏数据雷：恒生科技行情混进了台湾股市（误差 10 倍）、半导体上市前空白天被填成 `1.0` 造成单日暴涨十万倍、沪深 300 历史文件里残留了 57 行节假日随机假数。
  - 现在不仅全部清理干净，还新增了统一的数据洁净网关（`data_hygiene_gate.py`）：任何行情写盘前都要过分资产涨跌幅安检、交易日历检查和原子落盘，多标的长表必须按代码精确过滤，以后谁也别想把别的指数错当成恒生科技。
- **2. 彻底挤干“站在今天挑赢家”的水分，优先保障 `index_only` 低费透明池（同时保留全市场手动切换）**：
  - 以前选基金进本地湖仓时按近 1~3 年涨幅和星级排序，相当于“先挑出今天已经考上名校的人再回测”，导致主动基回测被灌水 `+107%`、指数基也被灌水 `+33%`。
  - 现在入库彻底禁用近几年涨幅和星级排名，只按低费率、成立满 3 年、流动性充足和主流赛道均衡覆盖客观入池；系统全栈默认优先使用透明低费的 `index_only`（纯债/短债/红利/宽基/黄金/海外宽基），同时完整保留 `full_market` 含主动基金手动开关，并在切过去时明明白白弹出偏差提示和打折后的保守实盘预期区间。
- **3. 砍掉“听起来高大上、实测反亏钱”的短期过拟合算子，消灭写死的假绩效数字**：
  - 实盘盲测证明，以前用 60 天数据去进化 7 维参数的遗传算法在真实样本外反而年化 `-0.61%`、回撤 `31.77%`（惨败于 0 参数固定先验 `+6.02%`），60 天专家动态加权也跑输简单等权。
  - 本次全部退役为 0 参数稳健先验，并同步清零了 Python 后端与 Android 端多处兜底写死的假夏普 `1.85`、假胜率 `62.5%` / `52.4%`、假年化 `11.93%`；同时把 Python 和手机端 Rust 的 70/30 样本外盲测与 Walk-Forward 全部改成了真正的历史切点隔离重算。
- **4. 彻底修好手机端（Android）77.7% 基金分类错位和宏观数据断更**：
  - 深度排查发现，手机端 Rust 引擎里沿用了旧版分类名，导致 269 只基金里整整 209 只（含全部纯债、黄金、海外 QDII）都错掉进权益类；且手机端宏观快照停留在 18~50 天前。
  - 现在由 Python 和 Rust 共享唯一分类契约（`bucket_contract.json`），实测 269/269（100%）精准命中、C1 债仓回归 83%，并把中美利差/估值/DR007 副表全部纳入每日云端刷新。
- **5. 装上关机也能跑的“防篡改前向黑匣子”，彻底治好模拟盘乒乓翻仓**：
  - 以前线上模拟实盘 `production_live` 在 12 天内连续 6 天乒乓翻仓烧费 `2.895%`，且代码里先删建仓日再算 7 天惩罚费导致少扣费。现在已把旧 12 天异常记录原样归档至 `production_live_legacy_v28` 不涂改，并以 `index_only` + 月度/大漂移迟滞 + 7 自然日硬锁仓重启干净新轨。
  - 云端 GitHub Actions 升级为三时间窗幂等触发抗漂移，每天将带 SHA256 密码学哈希链的前向验真记录追加写入独立只读分支 `oos-ledger`（防覆写、防 60 天停用、不靠电脑开机）；同时配套了 **Windows 零黑框定时脚本** 与 **NAS `agy2wind` 每晚 22:00 `crontab` 脚本**做本机/私有账本双保底。
- **6. 五大永久红线焊进自动化门禁**：
  - 全仓递归 AST 静态检查、全库数据洁净门禁、尾段 30% 暴力扰动零泄露测试、Python 现打 269 基真实紧凑包喂给 Rust `cargo test` 跨语言契约验证、以及哈希链 1 字节防篡改门禁全部纳入 CI 与每日发布前必跑门禁。

#### 工程改动索引
- 数据洁净与清洗：`AGY2_FundAdvisory/data_hygiene_gate.py`、`scripts/clean_corrupt_lakehouse_once.py`、`src/analysis/benchmark.py`、`data_loader.py`、`advisory_engine.py`、`scripts/build_daily_public_bundle.py`、`remote_bundle_sync.py`、`.gitignore`（纳入 `data/macro/interbank_rates.parquet`）
- 零偏差客观池与去过拟合：`market_lakehouse.py`、`goal_driven_selector.py`、`portfolio_optimizer.py`、`strategy_bridge.py`、`api_server.py`、`app_gui.py`、`docs/openapi_v1.json`、`web/src/{api/client.ts,pages/QuantLabPage.tsx,pages/RebalancePage.tsx}`
- Rust Android 契约与真 OOS：`AGY2_FundAdvisory/bucket_contract.json`、`mobile/agy2-core/src/{quant_engine.rs,router.rs,ledger_store.rs,compact_bundle.rs,lib.rs}`
- 双轨无人值守前向黑匣子：`paper_trading_verifier.py`、`forward_audit_logger.py`、`scripts/{run_daily_forward_tracker.py,install_windows_forward_tracker.ps1,launch_forward_tracker_silent.vbs,install_nas_forward_tracker_cron.sh}`、`.github/workflows/daily-market-data.yml`
- 永久门禁：`tests/test_v290_permanent_guardrails.py`、`tests/test_v27_three_pillars_institutional.py`、`.github/workflows/ci-quality-gate.yml`

## [v2.8.8] - 2026-12-15

### 大白话一句话总结：不玩文字游戏、不靠拉高纵轴“画饼”、每笔模拟收益都老老实实扣完手续费、算清分红再投资
- **1. 每笔回测和定投模拟都老老实实扣完手续费（绝不虚报收益）**：
  - 以前电脑端主回测已经扣过费，但单只基金详情页的「历史定投测算」、以及手机端（Android）的组合历史走势和定投模拟还没扣申购费与调仓摩擦。现在三端全部统一补齐：买 A 类基金老老实实按 1 折（0.12%）扣申购费、买 C 类/货基按 0% 算，组合走势扣掉建仓申购费和再平衡摩擦，让你看到的数字更接近真实到手收益。
- **2. 算定投收益不再被“分红除权”骗了（100% 红利再投资复权）**：
  - 有些红利基金、债基经常大比例分红，分完红单位净值会掉一截，但其实钱已经分到你手里了。以前单基定投测算用的是未复权单位净值，容易把好基金算成“看起来亏了”。现在统一改用「红利再投资复权净值」计算单基业绩和定投收益，分红复利一分不漏。
- **3. 债券曲线不再“把纵轴放大 10 倍装神曲线”（新增诚实比例）**：
  - 纯债、稳健组合一年原本只波动 3%～5%，以前图表纵轴自动拉伸，看着跟股票暴涨 50% 一样陡，容易让人产生错觉。现在全站 4 处净值与收益图默认开启「诚实比例」（保底 20% 视野），低波稳健就是真实的平缓斜率；想看细节波动时，点一下右上角「放大细节」就能随时切回放大视图。
- **4. 彻底堵死历史数据“用未来填过去”的边角漏洞，并写进自动质检门禁**：
  - 清理了代码里 25 处无上限向前倒填（`.bfill()`）的历史对齐写法，全部收紧为仅允许最多 5 个交易日的跨市场节假日错位对齐；并把「禁止未来函数 `shift(-1)`」「禁止无界 `.bfill()`」直接写进自动化 CI 质量门禁，以后谁也别想偷偷塞进去。

#### 工程改动索引
- Python：`fund_detail_service.py`（`_build_reinvested_adj_navs` + 外扣法申购费）、`winrate_engine.py`、`data_loader.py`、`advisory_engine.py`、`goal_driven_selector.py`、`extreme_cycle_analyzer.py`、`api_server.py`
- Rust (`mobile/agy2-core`)：`quant_engine.rs`（`simulate_portfolio_nav` + `rebase_otc` + `sim_dca` 扣费对齐）、`lib.rs`（`test_v288_rust_fee_deduction_and_dca_honesty`）
- Web：`web/src/utils/honestAxis.ts` + 接入 `BacktestCharts.tsx`、`ScenarioBacktestPanel.tsx`、`FundDetailPage.tsx`、`FundInspectorDrawer.tsx`
- CI 门禁：`tests/test_v288_quant_honesty_and_integrity.py` 已接入 `.github/workflows/ci-quality-gate.yml`

## [v2.8.7] - 2026-12-10

### 国内标普冠名 A 股 QDII 误判根治 × 哑铃策略成长/科技卫星仓位防拥挤修复
- **根治国内标普/道琼斯冠名 A 股基金误判为美股 QDII（Python + Rust 双端对齐）**：
  - `portfolio_manager.py`：新增 `PortfolioManager.is_domestic_branded_a_share(fund_name)` 静态方法，将「标普中国A股」「道琼斯中国A股」「A股红利」等境内资产从 QDII 判定中严格排除，同步修复 `is_qdii_fund`、`get_fund_valuation_reliability_tag` 与美股映射分支；
  - `valuation_engine.py`：将 `008163`/`008164`/`501029`（南方标普中国A股大盘红利低波50）显式锚定至 `H30269`（中证红利低波指数），并在 Tier-3 QDII 穿透入口加装国内标普防线；实测 `008163` 不再错误叠加 `gb_inx` 标普500 与离岸人民币汇率，而 `050025`/`017436` 等真美股 QDII 保持原外盘穿透不变；
  - `paper_trading_verifier.py`、`api_server.py` 与 Android Rust `mobile/agy2-core/src/ledger_store.rs` 同步排除规则，彻底消除三端持仓标签与估值偏差。
- **修复 C3/C4/C5 组合过度拥挤红利大盘、零成长/科技卫星仓位结构失衡**：
  - `paper_trading_verifier.py`：将 `006809`（泰康香港银行指数A）等红利/银行类资产严格归入 `dividend` 红利袖子，将 `sector_theme_index`（如科创/人工智能/半导体/成长科技类基金）纳入 `growth` 卫星袖子并采用独立 `growth_score` 筛选；升级哑铃权益切分（C1/C2 0%，C3 约 13.2%，C4 约 26.1% 双基分散，C5 约 38.5% 双基分散），并在严格 PIT 约束下重算 `public_paper_trading_nav.json`（完整保留 `production_live` 实盘冻结记录）；
  - `goal_driven_selector.py` 与 Rust `mobile/agy2-core/src/quant_engine.rs`：为目标导向选基器与优化权重下限同步引入成长卫星底仓硬约束（C1/C2 0%，C3 ≥ 10%，C4 ≥ 18%，C5 ≥ 25%，`dividend_defense` 纯红利防御模式自动豁免）。
- **配置修复与回归门禁**：
  - 修复 `mobile/src-tauri/tauri.conf.json` 版本行多余逗号导致的 JSON 语法缺陷；
  - 新增 `tests/test_v287_overseas_fix_and_growth_sleeve.py`（合入 CI 质量门禁）与 Rust `test_v287_domestic_sp_and_growth_satellite_floor` 单元测试。

## [v2.8.6] - 2026-12-08

### 底层量化数学口径硬化 × 跨端 2,000 路径混合蒙特卡洛对齐 × 4 级主动刷新与湖仓自动同步状态机
- **Python 底层量化引擎边界修复与防静默吞错**：
  - `portfolio_optimizer.py`：抽取欧几里得盒约束单纯形投影 `_project_box_simplex`，替换 ERC 与 Black-Litterman 的单次 `clip` 归一化，严格满足权重和 `1.0` 且全部落在 `[min_w, max_w]` 内；
  - `advisory_engine.py`：十维宏观新鲜度判定改用 `CalendarParser().count_trade_days(...) - 1 > 3`，彻底消除春节/国庆等长假后首个交易日误判 `stale`；
  - `paper_trading_verifier.py`：三归因纯债基准 `BOND_PROXY` 优先读取 `aligned_matrix_total_return.parquet` 中的真实 `H11009`（兜底 `930609`）区间收益，并以真实交易日历替代 `0.68` 近似折算；
  - `winrate_engine.py` & `goal_driven_selector.py`：压力测试短样本兜底改用隔离局部 `rng` 并显式标出 `is_fallback` 与 `sample_days`；`evaluate_goal_achievement` 替换裸 `except: pass`，记录告警日志并透出 `eval_error`；
  - `remote_bundle_sync.py`：为 `data-latest` 湖仓同步内置国内免代理镜像链（`gh-proxy.com` / `ghfast.top` / `gh-proxy.org`），强制远端 `manifest.json` 校验非空 `sha256` 摘要（缺省即拒收并无缝回退）。
- **Android Rust `agy2-core` 官方净值主权与混合蒙特卡洛跨端对齐**：
  - `trade_calendar.rs` & `live_net.rs` & `router.rs`：新增北京时间 15:00 收盘界限 `latest_completed_trade_date` 与可单测 `parse_fund_mnf_quote`，严格执行宪法第二条官方净值主权——仅当 `PDATE >= latest_completed_trade_date` 置 `is_official_nav = true`，盘后当日净值未出且无 `GSZ` 时绝不沿用昨日 `NAVCHGRT` 冒充今日；
  - `quant_engine.rs`：`run_block_bootstrap_mc` 升级为 **2,000 路径（70% CBB `block_len=10` + 30% 截断 Student-t $\nu=5$ `[-0.15, +0.15]`）+ 真实申赎摩擦扣费 + 期末达标口径**（Release 实测仅 `30ms`），并将 `avg_reach_months` 两处硬编码 `0.72` 全部改为 `rolling_goal_stats` 实算。
- **三端一致的 4 级主动刷新与自动湖仓同步状态机**：
  - `api_server.py`、`router.rs` 与 `web/src/api/client.ts`：统一在 `/api/v1/lakehouse/status` 透出 `latest_completed_trade_date` 与 `needs_sync`；
  - 新增 `web/src/utils/refreshStateMachine.ts` 并接入 `WorkbenchContext.tsx`：建立「L1 盘中 90s 防抖极速估值 → L2 盘后 20:00–22:00 官方净值单次回检 → L3 湖仓滞后 30 分钟冷却静默热更（`updated` 后自动联动 `loadCore` + `refreshTick` + 过期方案提示）→ L4 断网离线降级与联网自愈」四级非阻塞调度，页面隐藏自动暂停零后台耗电。
- **回归门禁**：新增 `tests/test_v286_quant_mc_and_sync.py`（7 项）与 Rust `test_v286_mc_parity_official_nav_and_lakehouse_sync` 并合入 CI 质量门禁。

## [v2.8.5] - 2026-12-02

### 手机端专属（< 768px）展示、布局、触控目标与底部弹窗深度优化（桌面端零改动）
- **全面屏安全区与触控标准对齐（WCAG 2.5.5 / 2.4.11）**：
  - `App.tsx` 主内容区、页脚与栈式 Toast 统一叠加 `env(safe-area-inset-bottom)`（`calc(5rem~5.5rem + env(safe-area-inset-bottom, 0px))`），`index.css` 新增移动端 `scroll-padding-bottom` 防止焦点被底部导航栏遮挡；
  - `BriefingDrawer.tsx` 补齐顶栏刘海安全区与底部安全区留白；`TopBar.tsx`、`ProactiveBriefingBanner.tsx`、`BriefingDrawer.tsx`、`DataCenterModal.tsx` 与 `HoldingsPage.tsx` 手机端按钮统一提升至 `40px~44px` 触控高度，`.inst-subtab` 移动端提升至 `44px`。
- **消除全站 2×2 KPI 卡片分割线错位**：
  - 修复 `HoldingsPage.tsx`（顶部资产 KPI + 收益归因）、`QuantLabPage.tsx`、`ExtremeCyclePanel.tsx`、`ScenarioBacktestPanel.tsx`、`DataCenterModal.tsx`、`CashflowModal.tsx` 等 6 处 `grid-cols-2 divide-y` 错位缺陷，移动端改为独立圆角卡片网格（`grid-cols-2 gap-2.5`），桌面端原样保持一体分割条。
- **底部弹窗化、独立「通知隐私」页签 & 移动端顶栏关键入口补齐**：
  - `DataCenterModal.tsx` 与 `QuickAddHoldingModal.tsx` 手机端改为全宽贴底弹窗（`mobile-bottom-sheet`，`max-height: 92dvh` + 底部安全区）；数据中心 5 个页签在手机端等宽全可见零截断，并将「三时段简报通知、手机首屏与 Android 隐私」拆出为独立「通知隐私」页签；
  - 移除会静默覆盖三时段闹钟的旧版 `14:25` 独立开关，统一由三时段简报闹钟托管；
  - `TopBar.tsx` 手机端顶栏新增带**数字角标**的显式简报铃铛按钮，并在 `···` 菜单顶部收入原先桌面端独占的「行情异常重试」「盘后日更（净值湖仓）」与「通知与隐私设置」入口。
- **宽表移动端卡片化**：
  - 为 `MarketSignalPage.tsx`（热门 ETF 溢价表，同步补齐 `overflow-x-auto`）、`HoldingsPage.tsx`（净值对账表 + 前瞻决策留档表）、`RebalancePage.tsx`（增量定投分配表）补充 `< sm`/`< md` 紧凑卡片视图，彻底告别窄屏横向拖拽。

## [v2.8.4] - 2026-12-02

### 三端快捷账本全生命周期 × 证监会持有期/FIFO规范审计修复 × 批量管理与一键撤销 × 未接线能力补齐
- **快捷增删改与双模编辑（Web / Windows Desktop / Android 三端同构）**：
  - **持仓页 1 步直达工具栏**（`HoldingsPage.tsx`）：常驻「`+ 新增持仓`」「`导入`」「`批量管理`」入口，顶栏账本下拉新增「`+ 新建 / 管理账本…`」快捷项；
  - **搜名即添弹窗**（`QuickAddHoldingModal.tsx`）：支持名称/拼音/6 位代码实时联想并自动拉取最新净值，支持**「按金额 + 持仓盈亏」**与**「按份额 + 成本净值」**双模录入，若账本已持有同代码基金自动弹出「追加买入（FIFO 新批次保留老份额免罚期）」与「覆盖校准」防误覆盖选择；
  - **行内双模编辑 + 持有天数 / 确认日持久化**：桌面端与手机端行内编辑均支持按金额/按份额双模切换与持有自然日修改，导入预览核对表同步支持按行调整持有天数。
- **批量删除、账本全生命周期与确定性一键撤销**：
  - 新增原子批量删除接口 `POST /api/v1/holdings/batch_delete` 与前端「批量管理」模式（含「一键勾选 `<¥200` 满7天免罚尾仓」），单次原子提交、仅生成 1 份冷备快照；
  - 双端补齐账本重命名/改现金（`PATCH /api/v1/ledgers/{id}`）、删除非保护账本（`DELETE /api/v1/ledgers/{id}`）、复制副本（`POST /api/v1/ledgers/{id}/clone`）、手动创建冷备（`POST /api/v1/backups`）及 JSON 备份双向导出/导入（`GET/POST /api/v1/ledger/export|import`）；
  - 所有写/删/批量操作均返回确定性 `undo_snapshot_id`，底部 Toast 直接提供 8 秒「**撤销**」按钮一键精准回滚，冷备快照列表升级为中文可读摘要，并修复 Windows 桌面端快照还原路径与内存缓存同步问题。
- **证监会官方持有期规范全链路深度修复 & 同类未接线漏洞清零**：
  - 根治 Python `POST /api/v1/holdings/reconcile` 与 `/api/v1/ledger/import` 未同步更新 `batches` 导致 `_recalculate_totals()` 回滚旧修改/清零新建持仓的严重 Bug，修复新建空白账本 `initial_cash=0` 静默变 ¥100,000 及合并导入可用现金翻倍漏洞；
  - 根治 `portfolio_manager.py` 近期 1~6 天批次永久冻结（终身禁赎）、`api_server.py` 0 天持仓 `0 or 30` 假值穿透、`lookthrough_analyzer.py` 绕过 `safety_lock`、`winrate_engine.py` 交易日/自然日赎回费单位混用与 Student-t 未截断、以及 Rust 端全路径硬编码 `30 天`、复权/单位净值混算峰值、当日涨跌幅分母偏差、A/C 类 5 档赎回费口径与 `POST /api/v1/watchlist` 忽略删除指令等问题；
  - 统一 Android 端 CSV / Markdown / JSON 全量导出走原生 SAF `AGY2Native.exportFile` 通道。

## [v2.8.3] - 2026-12-02

### 全端离线 OCR 分类头去噪 × 基金公司前缀精确匹配 × 手机端核对表自适应防裁切
- **过滤支付宝/银行截图分类头噪声（Rust `agy2-core` & Python `ocr_importer` 同构）**：
  - 过滤 `基金 13,705.37 ▲`、`活期存款 322.66`、`AI辅助投资` 等资产分组汇总栏与短标签行，并拦截标题前噪声明细泄漏进首只基金，彻底杜绝将汇总行误匹配为 `005801 工银印度基金美元` 等无关基金；
- **基金公司 2 字前缀强校验 & 东财简称归一化匹配**：
  - 在线/本地名称模糊匹配新增基金公司 2 字前缀校验（命中加权、错配扣分），并扩大东财检索候选至 20 条且支持 `上证科创板 → 科创 / 科创板` 等官方简称兜底，使 `易方达上证科创板人工智能ETF联接C` 精准识别为 `023565 易方达科创人工智能ETF联接C`（不再误配华夏同主题基金）；
- **移动端 OCR/文本解析核对表紧凑卡片化（`DataCenterModal.tsx`）**：
  - 手机端（`< sm`）改用双行紧凑核对卡片（首行展示勾选框、完整基金名称、代码与删除按钮，次行展示完整金额输入框），彻底消除窄屏下金额数字尾数与删除按钮被横向裁切的问题。

## [v2.8.2] - 2026-12-02

### Android 首次启动主动申请通知权限 × 真正主动推送闭环 × 原生 `goAsync()` 稳定性加固
- **Android 首次启动主动申请 `POST_NOTIFICATIONS` 权限**（`scripts/patch_android_edge_to_edge.py`）：
  - Android 13+ 首次打开应用延迟 900ms 自动弹出系统通知权限授权框（仅主动提示一次，不重复骚扰）；已授权设备启动时自动确保默认开启三时段精确闹钟排程；
  - 彻底移除易与 Tauri 2 冲突的 `WorkManager` 外部依赖，改用原生 `BroadcastReceiver.goAsync()` + 后台线程执行无头 JNI 简报计算与系统通知推送。
- **开屏即主动触达闭环**（`web/src/context/WorkbenchContext.tsx`）：
  - 打开工作台执行 `autoPrepareBriefing` 新生成未读简报时，若 Web 端已开启系统通知权限则立即推送系统通知并去重 `ack`（无需再等 30 秒轮询）。
- **Android 底部导航重排 & 全端人文陪伴语录升级**：
  - 移动端底部导航栏顺序调整为「量化方案 · 市场信号 · 调仓执行 · 持仓风控」（`web/src/components/MobileBottomNav.tsx`）；
  - 扩充三类场景人文陪伴语录（19 条去重精炼语录 + 「理性提醒 / 定投纪律 / 睡得着觉 / 止盈克制 / 风浪陪伴」标签），并统一桌面 Splash 与 Web/Android 移动端胶囊标签及换行对齐展示。
- **全端导入体验、数字输入框与存量平滑调仓深度修复**：
  - **Android 真离线中文 OCR**：集成内置离线版 `com.google.mlkit:text-recognition-chinese:16.0.1`（免 Google Play 服务，适配国产机型）与长图高清切片 `OcrBridge.kt` 及 R8 Keep 规则，手机端截图导入不再提示不可用；
  - **多行支付宝/蚂蚁财富文本精准解析（Rust & Python 同构）**：支持带空行、千分位逗号、名称内含数字（如 `华夏科创50ETF联接C` 精准锁定 `011613` 而非误判 `¥50`）以及「值在前、标签在后（`持仓金额 / 昨日收益 / 持仓收益`）」三联卡布局，精确还原金额与持仓盈亏；
  - **自由清空数字输入框（`NumericInput`）**：统一改造全站 9 处数字输入框，允许彻底清空与连续输入，不再在清空瞬间硬跳回默认值打断输入；
  - **「稳健低换手」真正保护存量核心基金**：禁止无理由要求清光老基金买 6 只陌生新基；按单基集中度上限（28%）与风险档位权益上限平滑微调，买卖金额资金守恒，逐笔展示 `当前% → 目标%` 与明确量化理由；同步修复 Android 端定投 `¥0.00`、资产配比 `9999.0%`、重仓重叠 `0.00%`、前瞻留档空字段与移动端页脚遮挡问题。

## [v2.8.1] - 2026-12-01

### 境内外 × 7 维精细资讯分类 × 真正主动三时段推送 × Android 阶段 B 系统通知与无头 JNI 后台计算 × Windows 通知加固
- **资讯源境内外二级分层与中英文分类（Python & Rust `agy2-core` & `build_global_news_feed.py` 同构升级）**：
  - 全量新闻条新增 `region_group`（`domestic` 境内 / `overseas` 境外）、7 大 `sub_category`（境内：`持仓官方公告`、`国内政策与宏观`、`A股市场与赛道`；境外：`海外央行政策`、`海外宏观数据`、`境外市场（中文）`、`境外一手原文（英文）`）及 `lang`（`zh` / `en`）结构化标注，简报 Schema 升级至 `1.1` 并输出 `grouped_news`；
  - 新增 `english_source_mode` 三档偏好（默认 `summary_fold` 中文为主 + 境外英文一手参考折叠、`inline` 并排展示、`zh_only` 仅中文过滤英文原文），前端 `BriefingDrawer` 清晰分栏展示「境内资讯」与「境外资讯」及 `中文` / `EN` 语言徽标。
- **让早/午/尾三时段真正「主动」起来**：
  - 新增 `POST /api/v1/briefings/auto_prepare` 与 `auto_prepare_on_open`（默认开启）：交易日首次打开应用自动静默生成当前有效窗口简报（补推窗口拓宽至盘前 `10:30`、午休 `13:15`、尾盘 `14:55`）；
  - 新增顶部轻量化可关闭 `ProactiveBriefingBanner` 主动简报条（支持「查看完整简报 / 稍后再看 / 不再提示」），未读即主动呈现在工作台上方，并新增 `GET /api/v1/briefings/diagnostics` 实时展示下次推送时间与通道心跳状态。
- **Android 真正用上系统通知 + 阶段 B 无头 JNI 后台计算（根治 4 大断链）**：
  - 排查并彻底修复 v2.8.0 Android 未触发系统通知的 4 大根因（设置页缺权限申请与测试按钮、`AGY2Native` 异步挂载竞态导致前端误判为 Web、静态低优先级接收器被国产 ROM 折叠/延迟、缺少后台无头计算）；
  - `mobile/src-tauri` 引入 `jni = "0.21"` 导出 `Java_com_agy2_fundadvisory_BriefingBridge_computeBriefingJson`，`scripts/patch_android_edge_to_edge.py` 注入 `BriefingBridge.kt`、`BriefingWorker.kt`（`WorkManager` 后台唤醒直接调用 Rust 引擎生成真实简报卡片 + `IMPORTANCE_HIGH` `BigTextStyle` 锁屏/横幅系统通知）、精确闹钟 `setExactAndAllowWhileIdle`（`SCHEDULE_EXACT_ALARM` 降级保护）及 `agy2-native-ready` 就绪事件；
  - 新增 4 项 Android 原生桥接能力（`getNotificationReadinessJson`、`requestNotificationPermission`、`openNotificationSettings`、`sendNativeSystemNotification`），设置中心直接展示通知权限/渠道/精确闹钟三项就绪灯并支持一键授权、同步闹钟与发送真实系统测试通知。
- **Windows 桌面系统通知透明化诊断与 WinRT 原生兜底**：
  - `desktop/src-tauri/src/main.rs` 停止静默吞掉 `tauri-plugin-notification` 异常，持久化诊断日志至 `<data_dir>/logs/notification.log`；插件失败时自动切换无黑框（`CREATE_NO_WINDOW`）WinRT `ToastNotificationManager` 原生兜底弹窗，并实时刷新托盘 Tooltip 与前端主动横幅（`window.__AGY2_REFRESH_BRIEFINGS__`）。

## [v2.8.0] - 2026-12-01

### 主动通知与每日三时段纯本地简报系统（阶段 A）× 四层金字塔消息源 × G1 全球权威双轨情报
- **交易日三时段确定性简报引擎（Python & Rust `agy2-core` 100% 同构）**：
  - 新增 `AGY2_FundAdvisory/briefing_engine.py`、`briefing_scheduler.py` 与 Rust `mobile/agy2-core/src/{briefing.rs,news_feed.rs,trade_calendar.rs}`，覆盖**盘前 `08:45`（隔夜影响摘要 + 盘前客观预期锚落盘）**、**午休 `11:35`（半日穿透估值 + 符合/强于/弱于预期核对 + 诚实归因）**、**尾盘 `14:30`（`14:30~14:50` 必达操作建议，无动作必推 `HOLD_STEADY`，离线必标 `OFFLINE_HOLD`）**；
  - 坚守零 LLM 纯本地事实卡片与归因诚实底线：无显著催化必直写“无显著突发消息，属常规波动/跟盘”，空仓自动切换全市场宏观摘要，通知栏默认金额脱敏防旁窥；
  - A 股真实交易日历统一打入 `PUBLIC_BUNDLE_WHITELIST` 与移动端 `bundle_meta.json`（`schema_version: 1.3`），并原子落盘 `briefings/trade_calendar.json`，非交易日与法定节假日 100% 静默。
- **四层金字塔消息源 + 方案 G1 全球免费权威情报双轨（零代理探测）**：
  - **轨道 A（纯境内直连必通）**：L1 东财 F10 持仓官方公告（只保留限购/分红/换经理/清盘 4 类高价值事件）+ L2 东财 101 焦点（31h 覆盖）与华尔街见闻标红（地缘黑天鹅分级放行）+ L3 东财 `push2` 外盘批量实时与全球宏观预期/公布值 + L4 降噪补充；
  - **轨道 B（GitHub Actions `news-latest` 独立 Release，零 git commit 污染）**：新增 `.github/workflows/global-news-feed.yml` 与 `scripts/build_global_news_feed.py`，交易日每日 4 次聚合美联储/欧央行/香港金管局/CNBC 官方 RSS 与全球宏观日历，客户端经国内加速镜像免代理拉取（6 小时鲜度门禁 + 双源交叉印证加权，超时自动静默回退轨道 A）。
- **三端送达与前端私行级交互体验**：
  - **Windows 桌面端**：集成 `tauri-plugin-notification` + `ureq` 唯一单例长轮询托盘通道，支持关闭主窗后准点弹出原生 Toast 与托盘右键「查看今日三时段简报」；
  - **Web 浏览器端**：新增 `web/src/utils/browserNotification.ts`，支持用户点击授权的原生浏览器系统通知、多标签页 `localStorage` 幂等去重、以及桌面壳下自动互斥防双弹；
  - **Android 阶段 A**：升级 `scripts/patch_android_edge_to_edge.py` 支持三时段 A 股交易日历闹钟、重启恢复 `BootReceiver` 与通知点击直达对应简报卡；
  - **前端 UI**：新增 `BriefingDrawer.tsx` 简报抽屉、TopBar 未读轻入口（移动端收拢入「更多」菜单零溢出）及设置中心「主动简报与三时段通知设置」面板。

## [v2.7.3] - 2026-11-30

### 底层量化正确性修复 × PIT 双轨样本外验真 × 组合防守深化 × 移动端顶栏重构
- **底层正确性与合规性彻底根治**：
  - **Android 离线指数与净值口径修复**（`mobile/agy2-core/src/{router.rs,quant_engine.rs}`）：拔除无指数快照时以单只基金净值冒充指数点位的逻辑（离线返回 `point: null` 与 `unavailable_reason: "offline"`）；修正 `is_official_nav` 仅当全部持仓确认为官方净值时才为 `true`（0 持仓必为 `false`）；新增 `index_feed_status`；维度 4/5 缺失时明确标注 `data_status: "missing"` 并按有效维比例定调；完善真实幸存者偏差声明；
  - **盘中估值 14:45–15:00 尾盘净采样**（`valuation_calibration.py` + Rust `ledger_store.rs`）：拒绝盘中早午盘时段与日期不符样本污染误差账本，删除官方涨跌幅缺失时用盘中估值自充的缺陷，启用 MAD 离群剔除与 10 日修复门槛；
  - **纸面交易时序与成本真实化**（`paper_trading_verifier.py`）：季度重选严格截断 `<= prev_date`，采用 `ffill(limit=5)` 消除 QDII 净值滞后期间虚假 0 波动，落实 `< 7` 交易日 `1.5%` 惩罚性赎回费与国内 T+1 / QDII T+3 在途资金 0 收益空仓期。
- **Point-in-Time (PIT) 双轨纸面验真体系**：
  - 新增 `AGY2_FundAdvisory/pit_universe.py`：历史节点严格屏蔽今日后验收益/星级/经理年限/规模字段，仅凭当时复权净值重算选池；
  - 升级 `public_paper_trading_nav.json`（`schema_version: 2.0`）为 **Track A（750 日 PIT 历史回测） + Track B（`production_live` 生产策略纯前向 T+1 实盘跟踪）**，并附加 5 日分块自助法（Block Bootstrap）90% 置信区间。
- **组合防守深化与估值去重**（`advisory_engine.py` + `api_server.py`）：
  - 估值因子组（③股债ERP / ⑥产业估值 / ⑨同温层）复合均值去重、剔除缺失/陈旧维度；
  - 黑天鹅熔断新增 `-10%` 主动降仓（`CB_DERISK_PCT = 10.0`），组合自身回撤达 60%/100% 容忍线分别触发软/硬降仓至最低权益下限，并引入 `< 5` 个百分点稳态不调仓滞后保护。
- **前端 UI/UX 精简与空状态完善**（`TopBar.tsx` + `MarketSignalPage.tsx`）：
  - 移动端（`< 768px`）将「导入」「检索」「人文开关」收拢进「更多」菜单并隐藏 `.ticker-bar`，为账本名称留足宽度；
  - 消除重复裁决徽章，0 持仓不再误报净值状态，指数离线时提供清晰空状态与「重试」入口，十维投票表展示「有效 X/10 维」并灰显缺失/陈旧维度，双轨模型卡片同步外显 90% CI 与显著性。

## [v2.7.2] - 2026-11-30

### 端到端安全与覆盖升级加固 × Android 原生能力补齐（方案 A）× 私行级专业排版重构
- **安全与无缝覆盖升级全面加固（Android × Windows）**：
  - **Windows 本地 API 零信任防护**：桌面 Sidecar 每次启动经 OS CSPRNG 生成 32 字节随机 `AGY2_AUTH_TOKEN`（环境变量传入），`api_server.py` 启用 `Host` 白名单防 DNS-Rebinding + `X-AGY2-Token` 常量时间鉴权（仅内存 `<meta>` 注入同源页面并设 `Cache-Control: no-store`），彻底防本机越权与跨页窃取；
  - **Windows NSIS 覆盖升级防文件锁**：新增 `desktop/src-tauri/nsis/hooks.nsh`（`NSIS_HOOK_PREINSTALL`）覆盖安装前安全终止托盘旧进程，配合 Win32 Job Object 零文件锁无缝升级；收紧桌面端 CSP，CI 自动发布 `SHA256SUMS-windows.txt`；
  - **Android 签名与清单元安全加固**：移除本机明文密码文件；CI 改用 `env:` 传参 + `trap` 退出清理 + Tag 正式发布缺失 Secret 强制 fail-closed + 公钥 SHA-256 指纹与 `versionCode` 校验；`AndroidManifest.xml` 强制 `allowBackup="false"` 与 `usesCleartextTraffic="false"`，启用严格同源 CSP。
- **Android 原生平台能力深度补齐（方案 A · `window.AGY2Native`）**：
  - 在「数据与账本 → 湖仓与客户端」新增原生隐私与提醒控制区：**防截屏与后台遮蔽（`FLAG_SECURE`，严格默认关闭）**、**系统指纹/锁屏验证（默认关闭）**、**工作日 14:25 尾盘本地定时提醒（`AlarmManager`，默认关闭、零后台常驻）**；
  - 调仓清单接入原生系统分享面板（`Intent.ACTION_SEND`），账本备份导出接入系统 SAF 文件选择器（`ACTION_CREATE_DOCUMENT`），底部导航与操作确认接入原生触感反馈（`HapticFeedback`）。
- **私行级专业 UI/UX 与排版重构**：
  - 收回 `v2.7.1` 过于口语化的问句，确立「专业克制主标题 + 精炼业务副标题 + 定性状态徽标 + ? 专业公式弹窗」四层排版体系；
  - **桌面端与移动端统一 4 大主导航命名**：`量化方案` / `市场信号` / `持仓风控` / `调仓执行`，优化卡片头部与指标字号梯度。
- **独立原生 Android（Jetpack Compose）开发文档**：
  - 新增 `docs/ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md`，提供独立仓库架构、Rust `agy2-core` 复用方案、主仓库路由/能力自动同步协议及同包名同密钥无缝迁移契约。

## [v2.7.1] - 2026-11-30

### 签名升级彻底修复 × 量化防来回换基优化 × Android 原生返回体验 × 全站通俗白话重构
- **Android 永久签名正式启用（告别“每次更新必先卸载”）**：
  - 查明根因为 GitHub Actions 未配置持久签名密钥导致每次编译随机生成新 RSA 密钥；现已配置 27 年持久 PKCS12 签名密钥库至仓库 Secrets（`ANDROID_KEYSTORE_*`），自 `v2.7.1` 起后续所有版本均支持**无缝覆盖安装、保留全部本地账本数据**（从 `v2.7.0` 升级到 `v2.7.1` 为最后一次需卸载旧版）。
- **Android 原生系统返回手势/物理返回键接管（`patch_android_edge_to_edge.py` + `App.tsx`）**：
  - 新增 `OnBackPressedCallback` 与前端 `window.__AGY2_HANDLE_BACK__` 桥接：按系统返回键优先关闭弹窗/抽屉/详情页，其次回退默认首页，首页再次返回弹出原生 Android `Toast("再按一次退出 AGY2 智投")` 防误退。
- **修复 `v2.7.0` 公开纸面实盘月度来回换基磨损漏洞（`paper_trading_verifier.py`）**：
  - 根治月度无迟滞重选导致的 `007751 → 001076 → 007751` 来回赎回交费问题，升级为**季度评估 + 存量持仓迟滞保护（+0.35 门槛）+ 偏离度超 8% 仅调权重不盲目换基**，C1~C5 近 60 日样本外表现全线提升 **`+1.34% ~ +2.24%`**，同时修正不足 120 日短窗夏普失真问题。
- **全站前端“深入浅出”白话化重构 & 手机端估值徽标补齐**：
  - 全面将晦涩英文缩写与金融黑话（如 `ERP / M1-M2 剪刀差 / CVaR99 / XIRR / Block Bootstrap / PCR / OOS / MA20 乖离 / IOPV / 影子追踪`）替换为一眼看懂的大白话主标题（如「钱是怎么赚的」「盘中估值准不准」「宏观经济温度计」「系统策略真账本」「收益体检与抗跌测试」「风险占比」「短期冷热」），同时保留全部 `?` 专业口径公式弹窗供进阶核验；
  - 补齐手机端持仓卡片的盘中估值可信度/自校准徽标，优化手机端系统策略真账本表格列宽实现 390px 零横向滚动。

## [v2.7.0] - 2026-11-29

### 机构级纯客观结构化三大支柱全面落地（Web × Windows 桌面端 × Android Rust 核三端同步）
- **支柱 1 · 盘中估值误差回检、四类客观归因与动态自修复（`valuation_calibration.py` + `valuation_engine.py` + Rust `ledger_store.rs`）**：
  - 建立长达 60 个交易日的私有「盘中估值 vs 盘后官方净值」配对误差台账（`data/valuation_error_ledger.json`，已纳入 `.gitignore` 绝不出机），自动实算 MAE / RMSE / 系统偏置 / OLS 有效仓位斜率与相关性；
  - 自动输出四类客观归因（高可信 / 仓位漂移 / 风格漂移重仓失效 / QDII 时差汇率错配 / 系统偏置）与 1–5★ 可信度徽标；
  - 严格遵守“盘后官方净值绝对主权不可覆盖”铁律，同时对满足统计显著性的穿透标的自动启用温和 OLS 动态仓位自修复；新增 `GET /api/v1/valuation/calibration`。
- **支柱 2 · 宏观信用/外汇储备周期 × 底层基本面质量 × 前十大重仓 Jaccard 去重叠（`structured_macro_fundamental.py` + `goal_driven_selector.py`）**：
  - 100% 纯客观结构化数据驱动（零外部 LLM API Key，零高频新闻噪声过拟合），自动融合股债性价比 ERP、央行 M1-M2 信用剪刀差、国家统计局官方制造业 PMI、外管局外汇储备（`$3.41万亿`）与中美 10Y 利差，产出客观宏观信用景气分与战术偏移参考；
  - 选基初筛融合规模清盘安全垫（严惩 `<0.5亿` 迷你基）、费率效率、估值分位与基金经理任期（`<90天` 预警），并直接拦截两只主动权益基金前十大重仓股 Jaccard 重叠度 `>= 50%` 的“假分散抱团”；
  - 组合结构化事件排雷哨兵（`GET /api/v1/diagnose/macro_fundamental`）实时扫描清盘红线、严限购/暂停申购、新换经理与高重叠抱团。
- **支柱 3 · 公开云端纸面实盘验真榜（C1~C5）+ 实盘收益三归因恒等式（`paper_trading_verifier.py` + `daily-market-data.yml`）**：
  - 每日随 `data-latest` 公开维护 `public_paper_trading_nav.json`（只增不改、严格 T-1 锁定权重 × T 日官方收盘净值零未来函数、实扣 0.12% 申购 / 0.50% 赎回真实摩擦），透明公开 C1~C5 五档模型相对沪深300全收益与股债50/50 的样本外真实收益、超额与回撤（`GET /api/v1/audit/paper_trading`）；
  - 实盘收益三归因引擎（集成于 `GET /api/v1/audit/trackers` 与「持仓管理 → 压测与审计」页）严格满足会计恒等式 **`市场 Beta + 选基 Alpha + 择时与交易纪律 == 组合总收益率`**，清晰量化“赚的是市场的钱、选对基的钱，还是管住手的钱”。

## [v2.6.0] - 2026-11-29

### 三端能力深度对齐（Web × Windows 桌面端 100% × Android 纯 Rust 量化全功能核）
- **Windows 桌面端 100% 完整继承（含离线长截图 OCR）**：
  - `scripts/build_desktop_sidecar.py` 与 `.github/workflows/release-desktop-windows.yml` 完整纳入 `rapidocr-onnxruntime`（PP-OCRv4 中文离线识别），彻底恢复冻结版 Windows NSIS 安装器的「长截图切片 OCR 导入持仓」能力。
- **Android 端彻底消灭 8 大空壳与写死缺口（`mobile/agy2-core` v2.6.0）**：
  - **真正云端 `data-latest` 一键热更新（`live_net.rs`）**：点击「立即安全日更」通过国内镜像（`gh-proxy.com` / `ghfast.top`）与 GitHub 直连回退拉取最新 `agy2-mobile-compact-v1.tar.gz`，经 SHA256 校验原子落盘并内存热重载；
  - **28,000+ 全市场基金实时估值 & 拼音检索 & 深度单基档案**：单次批量请求东财 `FundMNFInfo` 获取任意持仓基金官方净值/盘中实时估值；接入 `FundSearchAPI` 支持中文名/代码/拼音缩写（如 `hldb`）检索全市场；单基详情页补齐真实基金经理、季报前十大重仓股、行业分布、公司规模与费率；
  - **真实场内 ETF 溢价监控与重仓重叠穿透**：实算 8 大跨境/黄金 ETF 现价 vs IOPV 实时溢价率，并基于持仓季报前十大重仓股实算两两重合度；
  - **量化内核零写死全面升级（`quant_engine.rs` + `ledger_store.rs`）**：升级为真协方差迭代 ERC / 最小方差 / 红利核心 / 哑铃 4 模型独立求解器、**1,000 路径真 Block-Bootstrap 蒙特卡洛（严格满足 `CVaR99 ≥ VaR95`）**、真实多事件历史回撤与完整牛熊周期扫描、基于真实持仓权重的动态压力测试、调仓 C→A 省费置换 + 日限购自动拆单 + 调仓前后胜率对比、本地影子基线与前瞻审计持久化、以及 Android 7~16 状态栏安全区原生适配。

## [v2.5.0] - 2026-11-29

### 三路跃升：量化赚钱与守收益 5+1 底层漏洞修复 × Android-First 移动端壳层 × 场景化人文关怀陪伴
- **底层量化赚钱与守收益 5+1 核心漏洞根治**：
  - **沪深300/A500/上证50 宽基归类修复（`market_lakehouse.py`）**：修正 `classify_fund_bucket_10` 优先级（大盘宽基匹配优先于 `"增强"`），重洗湖仓使 `broad_index` 池由 2 只恢复至 **25 只**；
  - **港股红利/银行同源去重（`goal_driven_selector.py`）**：将港股银行与红利基金并入 `dividend_bank` 同源风格簇，消除 A 股红利+港股银行隐性抱团（`C4` 银行红利敞口从 `48.9%` 降至 `32.0%`）；
  - **真多周期 Walk-Forward 盲测（`goal_driven_selector.py`）**：由 2 组 2024–2025 顺风切分扩展为 **5 组 2021–2026 跨牛熊滚动切分**，强制覆盖 2022 熊市压力测试并输出 `wf_bear_avg_return_pct`；
  - **长持有期样本外 0.0% 误判修复（`portfolio_optimizer.py`）**：修正 `len(val_nav) <= holding_days` 短窗回退公式，消除 `C4 | 低费指数 | 24个月` 虚假 `0.0%` 胜率；
  - **非湖仓持仓 HWM 持久化 + 四档自适应移动止盈 + XIRR 期初本金守护（`phase2_workflow_engine.py` + `api_server.py`）**：新增 `data/holding_hwm_cache.json`（私有忽略）消灭 69% 非湖仓持仓止盈盲区；按高波动科技/成长/稳健宽基红利/固收+四档自适应止盈回撤参数，并修正高点回撤触及锁盈阈值后的判定漏洞；当流水缺失期初本金时自动告警并提供 `POST /api/v1/ledger/cashflows/seed_opening` 一键补录。
- **Android-First 移动端壳层与交互升级**：
  - 新增固定底部 4-Tab 导航栏（`MobileBottomNav.tsx`、`safe-bottom-bar` 刘海/全面屏安全区）、顶栏 `<sm` 紧凑徽标折叠（390px 零重叠）；
  - 新增手机端默认首屏自动落位「14:30 信号」且支持在「数据与账本 → 湖仓」自由自定义（持久化 `agy2_mobile_default_tab`）；
  - 量化实验室参数台 `<1280px` 升级为真 Bottom Sheet 底部浮层抽屉；持仓与矩阵页补充移动端卡片视图及卡片内联编辑份额/成本；全站 ECharts 开启 `tooltip.confine: true` 与触控友好 Tooltip。
- **场景化人文关怀陪伴体系（`humanisticCare.ts` + `HumanisticQuote.tsx` + `desktop/splash/index.html`）**：
  - 实施严格语境分层：日常加载、底栏与桌面启动页展示温和理性提示（如“基金有风险，投资需谨慎”“投资不是你唯一需要关注的，家庭也同样重要”）；重磅“无论你遇到什么样的绝境，想一想家庭……”仅在实盘单日大跌（`≤ -2%`）、累计深亏（`≤ -8%`）或极端回撤水下修复视角定向触发；顶栏提供一键静默开关。
- **验证与 CI 门禁**：
  - 新增 `tests/test_v25_quant_hardening_and_care.py`（5 项核心断言）并接入 `.github/workflows/ci-quality-gate.yml`。

## [v2.4.0] - 2026-11-29

### Phase 3：Tauri 2 Windows 原生桌面客户端、静默 Sidecar 托管与云端数据管道闭环修复
- **Tauri 2 Windows 原生桌面客户端（`desktop/src-tauri/` + `desktop/splash/`）**：
  - 全新 Rust + Tauri 2 原生桌面壳，支持双模 Sidecar 启动（优先内置 PyInstaller 冻结版 `agy2-engine.exe`，开发/源码态自动回退托管本机 Python 运行时）；
  - 严格执行 Windows 无黑框规范（`windows_subsystem = "windows"` + `CREATE_NO_WINDOW`）、Win32 Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）防孤儿进程残留、动态空闲端口探测（`18280` 优先 + 系统回退）与 `/api/v1/health` 极速探针；
  - 内置 `tauri-plugin-single-instance` 单实例唤醒、简体中文系统托盘菜单（打开工作台 / 重启量化引擎 / 打开本地数据目录 / 退出 AGY2）、关窗隐入托盘与私人银行风格离线即时启动页。
- **一键打包脚本与 GitHub Actions Windows NSIS 自动发行流**：
  - 新增 `scripts/generate_desktop_icons.py`、`scripts/build_desktop_sidecar.py` 与 `scripts/build_windows_desktop.ps1`，支持一键产出完整免 Python 环境的 Windows NSIS 安装包；
  - 新增 `.github/workflows/release-desktop-windows.yml`，在 `windows-latest` 自动构建、沙盒冒烟实测冻结 `agy2-engine.exe`、打包 NSIS 安装包并挂载至对应 GitHub Release；新增 `tests/test_phase3_desktop_tauri.py` 纳入 CI 门禁。
- **GitHub Actions 每日数据管道与本地同步闭环修复（`537f546`）**：
  - `daily-market-data.yml` 升级为有状态滚动续跑（同步前先拉取上次 `data-latest` 原子解压，彻底杜绝跨天丢失交易日）；
  - `akshare_compat.py` 补齐 `fund_purchase_em()`，`build_daily_public_bundle.py` 同步刷新 28,350 条全市场申购限购规则与 `aligned_matrix_total_return.parquet` 指数全收益矩阵；
  - `api_server.py` 与前端 `client.ts` / `WorkbenchContext.tsx` 默认开启 `prefer_bundle: true`，优先秒级拉取 `data-latest` 并在网络受限时自动无缝回退至本机直连东财。

## [v2.3.0] - 2026-11-28

### Phase 2：中国场外公募「赚钱 + 保收益」实操闭环与私人银行级 WebUI 美化
- **四大核心赚钱与守收益工作流引擎（`AGY2_FundAdvisory/phase2_workflow_engine.py` + `api_server.py`）**：
  - **智能分批建仓向导（`POST /api/v1/plan/staged_entry` + `StagedEntryModal.tsx`）**：按计划投入资金、当前宏观温度与估值位置生成 3~6 期分批建仓节奏、每期触发阈值与分标的金额明细；
  - **14:30 截单速览条（`GET /api/v1/trading/cutoff_brief`）**：紧贴中国场外公募 T 日 15:00 申赎截单规则，在市场与信号/调仓执行页直观呈现当日动作、7 天免罚红线与 T+1/T+2 确认日历；
  - **持仓级三阶移动止盈雷达（集成至 `/api/v1/holdings` + `HoldingsPage.tsx`）**：逐只追踪持仓收益率与高点回撤，按「浮盈达标 / 回撤预警 / 分批落袋」三阶触发止盈守护，防范“坐过山车”；
  - **精确 XIRR 资金加权年化收益与私有现金流账本（`GET/POST/DELETE /api/v1/ledger/cashflows` + `CashflowModal.tsx`）**：支持按账本独立记录申购/赎回/分红流水（`data/cashflows_*.json` 本地私有、`.gitignore` 隔离），牛顿法精确求解个人真实 XIRR。
- **全站私人银行级制度化视觉打磨（`web/src/index.css` + 4 大页面与组件）**：
  - 统一温润画布 `#F4F7FB`、无单位行高、`rem` 流式 KPI 字号、`color-mix(in oklab, ...)` 语义高亮、`forced-colors` 无障碍回退与原生 `<dialog>` 弹窗交互；
  - 量化实验室矩阵表合并配比/建议金额列，实测 `1440×900` 桌面端 `0px` 横向滚动条、`390×844` 移动端零页面溢出；优化顶栏账本选择器宽度与 ECharts 拥挤度四象限坐标轴间距，彻底消除标签重叠。
- **测试与 CI 升级**：
  - 新增 `tests/test_phase2_money_making_workflow.py`（5 项全覆盖），并接入 `.github/workflows/ci-quality-gate.yml`；全量回归 **41/41 PASS**，GitHub Actions 前端构建与后端量化门禁双绿通过。

## [v2.2.0] - 2026-11-27

### Phase 1：中国场外公募量化底座加固、真 Walk-Forward 样本外验证与云端每日数据管道
- **中国场外公募主数据与 13 大类净值湖仓净化**：
  - 引入 `data/master/fund_catalog.parquet` 与 `data/master/fund_trading_rules.parquet`，将场外基金精细划分为 13 个资产风格桶（新增独立 `short_bond` 短债盾）；
  - 全链路剔除锁定期/持有期封闭基、仅场内 ETF、挂羊头卖狗肉伪海外与伪黄金基金，清洗出 269 只纯净场外真复权净值湖仓，确保买入建议 100% 可在银行/支付宝/天天基金直接申购。
- **严格样本外防泄漏与宏观择时内核对齐**：
  - `winrate_engine.py` 实现严格 70/30 样本外切分与真 Walk-Forward 滚动盲测，彻底隔离样本内调参与样本外绩效评估；
  - `advisory_engine.py`、`goal_driven_selector.py` 与 `portfolio_optimizer.py` 对齐宏观信号内核，新增熊市左尾降仓阻尼与 A/C 类份额申赎费率真实映射。
- **GitHub Actions 云端每日公开数据管道与国内免代理同步**：
  - 新增 `.github/workflows/daily-market-data.yml` 与 `scripts/build_daily_public_bundle.py`，工作日盘后自动构建全量与移动端紧凑二进制数据包，通过量化防泄漏门禁后发布至 `data-latest` Release；
  - 新增 `AGY2_FundAdvisory/remote_bundle_sync.py` 支持国内免代理镜像拉取与 SHA256 校验，并同步更新 `Dockerfile` 预置 `seed_data/master/`；新增 `tests/test_phase1_quant_integrity.py`（11 项全通过）。

## [v2.1.2] - 2026-11-27

### AkShare 1.20+ 全量双版本兼容、无种子容灾重建与 Docker 官方化
- **新增 AkShare 跨版本兼容层（`AGY2_FundAdvisory/akshare_compat.py`）**：
  - 一次性兼容 AkShare `1.14~1.19` 与 `1.20.41~1.20.70+` 的全部 **7 处更名/重构接口**：`index_hist_csindex`（原 `stock_zh_index_hist_csindex`）、`index_value_csindex`（原 `stock_zh_index_value_csindex`）、`index_zh_daily_em`（原 `stock_zh_index_daily_em`）、`index_zh_spot_em`（原 `stock_zh_index_spot_em`，默认查 `沪深重要指数`）、`calendar_trade_date_hist_sina`（原 `tool_trade_date_hist_sina`）、`bond_zh_us_yield_em`（原 `bond_zh_us_rate`）与单基历史净值 `fund_open_fund_info_em`（修复 `market_screener.py` 对 `fund_open_fund_daily_em` 的参数失配）；
  - 彻底根治新机器/容器按 `requirements.txt` 安装新版 AkShare（如 `1.20.70`）后触发 `AttributeError` 导致 6 个核心接口返回 HTTP 500 的问题；并在 `akshare_compat.py`、`trading_calendar.py`、`strategy_bridge.py` 补充进程级并发锁，根治空卷冷启动多线程同时初始化 `py_mini_racer` (V8) 触发 `IsConfigurablePoolInitialized` 崩溃的隐患。
- **彻底解除私有中间表硬依赖 & 引入启动种子自举（Docker 持久化卷免疫）**：
  - `data_loader.py` 的 `_build_matrix_from_source()` 不再硬读 5 个未入库私有中间 Parquet（`000688.SH.parquet`、`399006.SZ.parquet`、`AU9999.SGE.parquet`、`global_indices.parquet`、`fx_rates.parquet`），本地缺失时自动通过公开接口（`sh000688` + `sz399006`、`Au99.99`/`518880`、`513500`）在线重建完整 2018-至今全收益矩阵；
  - `runtime_paths.py` 新增 `AGY2_SEED_DIR` 与幂等原子自举函数 `bootstrap_public_seeds()`，`market_lakehouse.py` 与 `strategy_bridge.py` 全面切换至动态路径解析；
  - 仓库正式内置官方多阶段 `Dockerfile`、`docker-compose.yml`、`.dockerignore`，将 7 个公开市场基准种子预置至镜像只读目录 `/app/seed_data`，彻底杜绝宿主机空白 `- ./data:/app/data` 挂载卷遮盖种子文件，并补齐 `requirements-api.txt` 与 `pyproject.toml` 依赖清单。
- **后端容灾降级与前端边界打磨**：
  - `api_server.py` 根路由 `/` 正式支持 `GET` 与 `HEAD`（消除反向代理/探针 `405 Method Not Allowed` 日志刷屏）；`/api/v1/overview` 在极端无网+空卷故障下优先返回实时指数并输出显式 `DEGRADED` 状态而非 HTTP 500；
  - `QuantLabPage.tsx` 在求解无结果（`0 只`）时不再误显示 `权重 100.0%`，`TopBar.tsx` 补齐总览加载失败后的常驻重试指示；
  - 新增持久化回归测试套件 `tests/test_akshare_compat_and_seed_bootstrap.py`，全链路实测模拟 AkShare 1.20.70 严格模块、空 `AGY2_DATA_DIR` 种子自举与无私有文件在线重建。

## [v2.1.1] - 2026-11-27

### 初次部署加固与专业量化口径一致性修复
- **初次部署与跨平台依赖完整补齐**：
  - `requirements.txt` 补齐 `fastapi`、`uvicorn`、`python-multipart`、`pyarrow`、`akshare`、`pypinyin`、`Pillow`，并为 `pywin32` / `pefile` 添加 `; sys_platform == "win32"` 平台约束，解决干净机器及 macOS/Linux 安装报错与拼音检索缺包问题；
  - `api_server.py` 根路由在 `web/dist` 未编译时返回中文构建指引页（替代裸 `{"detail":"Not Found"}`）；
  - `start-agy2-web.vbs` 改用纯 ASCII 注释并自动探测 `py -3` / `python`，同时清除遗留 `launch_gui.vbs` 与 `start_silent_service.vbs` 中的个人本机路径硬编码。
- **宏观定调全链路仲裁与全天候风格桶分散加固**：
  - `api_server.py` 提取 `_arbitrate_market_verdict(snap)` 统一仲裁技术均线与十维量化投票，消除顶部/总览与蓝图/报告中“均线报深度大熊市 vs 十维投票 6多1空”自相矛盾问题，全接口一致输出 `左侧筑底分歧 / 均衡分批布局` 及完整 `vote_summary`；
  - `goal_driven_selector.py` 升级 `_enforce_exact_fund_bounds`，新增分档纯债固收总权重下限（`C1: 48%` ~ `C5: 5%`）与非债单一风格桶总上限（`C1: 25%` ~ `C5: 56%`），使 `C3 均衡 · 全天候 (ERC)` 单一风格桶集中度由 `69.3%` 降至 `42.0%`、纯债底仓由 `11.2%` 升至 `31.0%`、单基最大 PCR 由 `51.5%` 降至 `42.8%`。
- **数据透明度与专业交互细节完善**：
  - `scenario_rebalancer.py` 与 `/api/v1/tools/etf_premiums` 彻底移除离线兜底中的伪实时 `datetime.now()`，改用真实文件 `mtime` 或标明 `"离线参考样本"` 并透传 `is_offline_snapshot` / `snapshot_timestamp` / `source_label`，前端「热门场内 ETF 溢价预警」卡片头部显式渲染琥珀色离线快照徽章；
  - `WorkbenchContext.tsx` 解除初始 `activeLedgerId='combat_29_funds'` 硬编码，并在 `HoldingsPage.tsx`、`MarketSignalPage.tsx`、`RebalancePage.tsx` 补齐未就绪守卫（消除首屏重复请求）与调仓页空账本专业引导态；
  - `RebalancePage.tsx` 针对「稳健低换手」模式下达标率小幅收敛补充专业归因条与一键切换「对齐实验室方案」入口；
  - `QuantLabPage.tsx` 矩阵表与 `BacktestCharts.tsx` 资金占比 vs PCR 分组柱状图均针对负 PCR 纯债标的增加翠绿高亮与「负相关对冲」语义注解。

## [v2.1.0] - 2026-11-27

### 机构级投研工作台重构（宽屏顶栏 × 实验室可折叠分栏 × 可操控量化终端）
- **一级信息架构彻底重构（4 大互斥工作区 + 34px 实盘状态 Ticker）**：
  - 全新 `48px` 极简深海墨蓝顶栏 + `34px` 实盘状态 Ticker 带（宏观定调、沪深300/科创50/中证红利、本地真净值湖仓与盘后安全日更），彻底取代旧首页占 1/3 屏高的大块广告牌英雄区与 6 屏无限瀑布流；
  - 拆分为 **量化实验室（默认首屏）**、**市场与信号**、**实盘与风控**、**调仓执行** 4 大纯粹工作区，正式移除原 `448px` 垃圾桶式 `ProAnalysisDrawer`，将十维量化投票矩阵、场内 ETF 溢价预警（吸顶限高滚动表）、底层重仓股交叉重叠穿透、A/C 类份额费率精算器全部按专业投研工作流无损归位。
- **从“静态报表”进化为“可操控量化终端”**：
  - **单基排除 / 锁定全链路闭环**：`goal_driven_selector.py` 与 `api_server.py` 五大端点（`/quant/solve`、`/recommend/blueprint`、`/charts/backtest_curves`、`/charts/scenario_backtest`、`/rebalance`）全面透传 `exclude_codes` / `include_codes` 及缓存键，彻底杜绝下游“幽灵复活”；内置前置大类约束冲突校验与 `index_only` 自动解绑主动基金锁定提示；
  - **高密度组合配置矩阵表**：替代旧版 6 张臃肿卡片，支持按权重/PCR/量化分/MA20乖离排序，直接透传单基真实 `MA20乖离/短线温度`，支持行内一键「锁定 / 排除」立即全市场重算；
  - **A/B 多方案公平对比与投研报告导出**：新增 `SnapshotCompareView`（`localStorage` 持久化最多 4 组方案），强制绑定湖仓截止日与固定「近 1 年 + 全周期」双口径指标（`benchmark_horizons`）防错窗对比，提供标的权重 & PCR 横向 Diff 矩阵及过期快照一键重算刷新；支持一键导出 Markdown 投研报告与结构化 JSON。
- **机构级视觉净化与零原生弹窗交互层**：
  - 清零全站彩虹渐变 KPI 卡、6 色左竖杠、三层叠罗汉异色横幅与常驻 `ChartReadingGuide` 新手教学框，全站统一底线式 Underline Sub-Tabs 与 `?` 专业口径审计浮卡（`MetricTooltip`）；
  - 新增右侧 `520px` 浮层 **Fund Inspector 检查器**（不跳页、不挤压主图表，展示配权公式、精准近 1 年走势、十大重仓与锁定/排除快捷控制，支持一键展开全屏 5 维档案）；
  - 新增统一 **数据与账本中心**（`DataCenterModal`）与自定义 **确认弹窗**（`ConfirmDialog`），文本粘贴与离线 OCR 均先走预览核对表（支持改金额、删误识别行后经 `POST /api/v1/import/commit` 所见即所写落盘），全站彻底清零 `window.prompt / confirm / alert`；
  - 新增 `Ctrl/Cmd + K` **全局命令与全市场基金检索面板**（`CommandPalette`），并通过 `WorkbenchContext` 懒加载保活机制保障跨 Tab 切换零重载、后台求解不中断。
- **质量与三端验证**：
  - 新增 `tests/test_institutional_workbench_api.py`，全套核心回归 **27/27 PASSED**，四大只读裁判文件 SHA256 100% 校验一致；
  - 升级 `scripts/verify_route1_web_six_dim.py` 覆盖单基排除重算、A/B 双方案对比、检查器、数据中心核对表与三端视口（`1440×900` / `1280×800` / `390×844` 均 `0px` 水平溢出，`0` 控制台/网络报错）。

## [v2.0.3] - 2026-11-26

### 全新机器零配置开箱即用热修复
- **彻底解除遗留 `src.parsers.calendar_parser` 依赖**：新增零外部依赖的自包含交易日历模块 `AGY2_FundAdvisory/trading_calendar.py`，并切换 `data_loader.py` 与 `trading_clock_fee.py` 引用，根治新机器部署时因缺失旧 `/src/` 目录导致的 `'CalendarParser' object has no attribute 'get_trade_days'` 崩溃及首页信号加载卡死问题。
- **随仓附带纯公开市场基准种子数据（~4.9 MB，0 个人隐私数据）**：在 `.gitignore` 中精准白名单放行 7 个公开市场指数与 266 只公募基金复权净值基准文件（`aligned_matrix_total_return.parquet`、`market_elite_nav_matrix.parquet`、`market_elite_meta.parquet`、`market_elite_sync_status.json`、`bond_zh_us_rate.parquet`、`chinabond_yield_curve.parquet`、`index_valuations.parquet`），新机器 `git clone` 后首秒即具备完整十维宏观定调与 266 只真净值湖仓，且所有个人账本/持仓继续 100% 隔离不入库。

## [v2.0.2] - 2026-11-26

### 全市场 28,177 只离线真净值湖仓、极端周期修复引擎与全站图表真联动
- **全市场 28,177 只离线漏斗与防封禁真净值湖仓（`market_lakehouse.py` / `scripts/sync_market_lakehouse.py`）**：
  - 彻底打破固定 12 只基金池限制，从全市场 28,177 只基金经合规初筛、10 大风格桶均衡配额、静态 CDN 断点续传与熔断保护（2 并发 + 随机抖动），提取红利再投资真复权净值（`Data_netWorthTrend.equityReturn`）与单基真实规模（`Data_fluctuationScale`）构建本地精英真净值湖仓；
  - 支持盘后防封禁超轻量增量日更（`FundMNFInfo` 50 只/批，仅需 6~8 次请求，< 1 秒，内置 30 分钟冷却），并提供离线 Wind CSV/Parquet 导入工具（`scripts/import_wind_nav_lakehouse.py`）。
- **真全市场目标驱动求解器与跨周期防偏差引擎（`goal_driven_selector.py`）**：
  - 支持「全市场量化海选（主动精选 + 指增 + 固收+ + 纯债 + QDII + 黄金）」与「仅指数/宽基低费池（0 主动基金）」双模式切换；
  - 统一 1,200 交易日跨周期公平评估窗口（穿越 2022 熊市与 2024 反转，根治 2023 熊底新发基幸存者偏差）+ Pairwise 相关性去冗余（`|corr| <= 0.82`）+ `WinRateOptimizer`（SLSQP/HRP/CVaR/半凯利与局部换基）+ 盒式单基/大类双红线投影；
  - 新增异步 4 阶段实时进度求解接口（`POST /api/v1/quant/solve` + `GET /api/v1/quant/solve/{job_id}`），前端显式「启动全市场量化求解」CTA、脏参数提醒与全市场选基漏斗条；
  - 主回测曲线与双万次蒙特卡洛 100% 采用终选基金自身真实复权净值（绝不静默退化为沪深 300 替身），并输出目标收益 vs 历史回测偏差归因卡。
- **极端行情修复天数、完整周期与三阶量化止盈引擎（`extreme_cycle_analyzer.py` + `ExtremeCyclePanel.tsx`）**：
  - 两阶段无偏 10,000 次蒙特卡洛预计极端修复天数（谷底回本 / 高点回本 / P50 / P75 / P90 vs 沪深 300）+ 历史四大极端行情真实修复天数表（早于共同成立日事件明文标注「同风格基准参考」）；
  - 全历史「高点 → 低点 → 回本 → 下一轮高点」完整周期时长与收益拆解 + 三阶动态止盈锚点与当下宏观周期定位。
- **全站图表真联动与跨页调仓升级（方案 A 全链路闭环）**：
  - 根治全市场新基金 `MA20 乖离 +0.0%` 盲区：`lookthrough_analyzer.py` 优先基于本地真净值湖仓实算每只基金真实近 20 日涨跌与乖离；拥挤度象限默认联动当前推荐方案标的并支持一键切回当前账本持仓；
  - 「历史情景回测」彻底联动当前全市场求解权重与真实复权净值（早于共同成立日透明衔接 10 桶基准并展示顶部提示）；
  - 「累计净值对比」板块第 3 张图升级为「资金占比 vs 真实风险贡献 (PCR)」分组柱状图；
  - 「调仓参考方案」目标收益升级为 `2%~60%` 自由数字输入、动态承接真实风险档位，并新增「稳健低换手（平滑调优·默认）」与「对齐首页全市场方案」双目标模式切换。
- **工程与测试加固**：
  - 修复 `.gitignore` 未锚定 `src/` 导致 Tailwind CSS v4 扫描遗漏的问题；
  - 新增 `test_goal_optimizer_and_extreme_cycles.py`、`test_full_market_lakehouse_and_solver.py`、`test_full_linkage_plan_a.py`，核心回归 25/25 全部通过，4 个只读裁判文件 SHA256 100% 校验一致。

## [v2.0.0] - 2026-11-25

### Major Architecture & Product Upgrade
- **全新现代 Web 前端（React 19 + TypeScript + Tailwind CSS + ECharts）**：
  - 彻底重构信息架构为极简顶栏 + 三大主工作台（「今日信号与选基」「我的持仓与体检」「调仓参考方案」）+「专业分析」右侧工具抽屉；
  - 采用私人银行深海墨蓝与冷雾灰三层视觉体系，首屏加载 `< 1s`，桌面（1440px）与移动端（390px）全页 0 水平溢出；
  - 支持 FastAPI 单端口（`127.0.0.1:8000`）一体化静态托管与 Windows 无黑框一键启动器 `start-agy2-web.vbs`。
- **目标驱动 × 基金详情多因子量化决策引擎（`goal_driven_selector.py`）**：
  - 支持用户设定「目标时间区间（6个月 / 1年 / 2年 / 3年）× 目标收益率（%）」，实算全历史滚动达标概率、中位收益、P05 最差情景与风险-收益碰撞提醒；
  - 并发采集基金详情真数据（夏普、卡玛、最大回撤、波动率、净值新高率、信息比率、跟踪误差、规模、费率、经理稳定性），输出 0~100 多因子得分并对配置权重实施因子倾斜优化；
  - 调仓参考页同步对比「调仓前当前持仓 vs 调仓后目标组合」的目标达标概率变化。
- **10 维度基金深度详情工作台（`fund_detail_service.py` + `FundDetailPage.tsx`）**：
  - 全站任意基金卡片/表格行一键点击进入，涵盖：业绩走势图、单位/累计净值图、历史业绩表、历史净值表、自定义金额定投测算表、4 大类 + 8 小类量化分析指标与雷达图、持仓资产/行业/前十大重仓股、现任与历任基金经理、基金档案与产品概要、交易规则与阶梯费率、最新官方公告。
- **多周期实时联动回测与历史情景回测**：
  - 首页成绩单与净值/回撤曲线支持 `近3个月 / 近6个月 / 近1年 / 近2年 / 全周期` 切换，并与所选量化模型、风险档位、基金只数实时联动；
  - 新增「历史情景回测」（`2021-02 核心资产高位` / `2022-04 底部反弹期` / `2024-09 政策转向期` / `近 1 年区间` 及自定义起点）。
- **10 项老版本高价值功能补齐与专业直白命名统一**：
  - 补齐净值对账、行内编辑份额/成本、CSV 导出、调仓效果追踪、极端行情压力测试、大额限购分批买入计划、基金分红方式建议、自选检索增删、A/C 费率对比器与热门场内 ETF 溢价预警。
- **Clean Layering 技术债收口与隐私脱敏**：
  - 新增 Layer-0 零依赖 `domain_models.py`，全面接入 `runtime_paths.py`，修复写入后缓存脏读、C转A硬编码、勾选持久化与新钱定投字段对齐；
  - 从公开仓库彻底移除个人持仓账本、历史快照与含持仓截图，强化 `.gitignore` 隐私保护。

## [v1.0.7] - 2026-11-19
- 官方净值与盘中双轨对账、秒级批量湖仓引擎、实战组合自洽重塑与三层渐进式终端。
