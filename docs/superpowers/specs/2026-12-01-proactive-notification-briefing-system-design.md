# AGY2 主动通知与每日三时段简报系统设计文档

- **日期**：2026-12-01
- **适用范围**：Windows 桌面端（Tauri + Python Sidecar）、Web 浏览器端（本地后端）、Android 移动端（Tauri + Rust `agy2-core` + Kotlin Native）
- **选定方案**：方案三（统一双端简报内核 + 分阶段 A / B 渐进落地）+ Web 浏览器原生通知 + **方案 G1（四层金字塔消息源 + GitHub Actions `news-latest` 全球权威双轨）**
- **状态**：待用户审阅批准（`brainstorming` 设计阶段，已完成消息源升级与代码库工程复核）

---

## 1. 产品定位与不可违背的四条铁律

本系统不是高频盯盘的“涨跌噪音警报器”，而是契合场外公募基金 `T+0 15:00` 申赎节律的**每日三时段纯本地投顾事实简报系统**。所有实现必须无条件服从以下四条铁律：

1. **三时段确定性节律（交易日专属）**：
   - **盘前简报（默认 `08:45`）**：梳理昨夜对当前持仓有影响的外盘/汇率/宏观变化与关键快讯；若当前账本空仓（持仓基金数 `== 0` 或总市值 `< 1 元`），自动切换为影响 A 股整体最重要的市场与宏观消息摘要。
   - **午休简报（默认 `11:35`）**：说明上午盘面与持仓发生了什么、大致由何驱动，并严格对照当日盘前客观预期锚，给出**“符合 / 强于 / 弱于预期”**的量化核对结论。
   - **尾盘简报（默认 `14:30`，强制约束在收盘前 30 分钟内 `14:30~14:50`）**：每个交易日**必然推送一次**今日操作建议——即使模型判定无需调仓，也必须给出明确的“今日按兵不动，继续持有”定调，消除临近 15:00 的不确定感。
2. **归因诚实底线（绝不事后编造理由）**：
   - 信息呈现严格遵循**「量化模型结构化信号优先 → 持仓/赛道匹配快讯原条 → 非大模型确定性规则汇总」**三层结构，**零外部 LLM 依赖、零 API Key、零个人持仓出机**。
   - 当盘面涨跌没有命中高相关突发快讯或明确外盘/宏观催化时，归因结论**必须如实写明**“无显著突发消息，属常规情绪/跟盘波动”（或“主要受大盘/外盘波动传导，无新增持仓突发催化”），严禁拉扯无关新闻硬编因果。
3. **真实交易日历与新鲜度红线**：
   - 双端共享中国 A 股真实交易日历（覆盖春节、国庆、五一、端午、中秋等法定休市日），非交易日默认 **100% 静默零误报**。
   - 盘中估值与快讯严格校验当日时间戳；网络离线或源站超时时，**严禁拿昨日旧涨跌幅或静态回退常数冒充今日实时行情**，卡片必须标记 `data_quality = "degraded_offline"` 并提示“当前离线/数据未就绪，暂不构成操作依据”。
4. **通知栏隐私脱敏与防双弹红线**：
   - 系统通知弹窗（Windows Toast / Web 浏览器通知 / Android 通知栏）默认开启**金额脱敏模式（`mask_amounts_in_notification = true`）**：弹窗正文只显示涨跌幅百分比、赛道/基金简名与动作方向，**不暴露具体持仓总金额与盈亏元数**（用户可在设置中自愿关闭脱敏）。
   - 同一终端绝不重复弹窗：Tauri Windows 桌面端运行时，前端通过后端注入标识自动禁用浏览器 `Notification` 通道，统一由 Windows 原生托盘通道送达；所有通道按 `briefing_id` 幂等去重。

---

## 2. 总体架构与分阶段交付边界

### 2.1 三端统一分层架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    统一简报协议 (DailyBriefingCard v1)                   │
│   slot: pre_market | midday | pre_close   +   PreMarketAnchor (预期锚)   │
└───────────────┬─────────────────────────────────────┬───────────────────┘
                │                                     │
   ┌────────────▼────────────┐           ┌────────────▼────────────┐
   │  Python 量化后端         │           │  Rust agy2-core 轻内核   │
   │  (Windows 桌面 + Web)   │           │  (Android App + 无头JNI) │
   ├─────────────────────────┤           ├─────────────────────────┤
   │ • briefing_engine.py    │           │ • briefing.rs           │
   │ • briefing_scheduler.py │           │ • news_feed.rs (7x24)   │
   │ • trading_calendar.py   │           │ • trade_calendar.rs     │
   │ • REST /api/v1/briefings│           │ • REST /api/v1/briefings│
   └──────┬────────────┬─────┘           └──────┬────────────┬─────┘
          │            │                        │            │
     [阶段 A]      [阶段 A]                 [阶段 A]     [阶段 B]
          ▼            ▼                        ▼            ▼
  Windows Tauri   Web 浏览器              Android WebView  Android 无头后台
  原生 Toast      Notification API        应用内简报中心    AlarmManager +
  (托盘常驻长轮询) (标签页开启时)          + 日历精准闹钟    WorkManager -> JNI
```

### 2.2 阶段 A 与阶段 B 精确切分

| 维度 | 阶段 A（内核闭环 + Windows/Web 完整推送 + Android 简报页与日历闹钟） | 阶段 B（Android 锁屏后台无头精准内容推送） |
| :--- | :--- | :--- |
| **共享数据底座** | ① `remote_bundle_sync.py` 白名单与 `build_daily_public_bundle.py` 纳入 A 股交易日历并写入 `bundle_meta.json`；② 新增 `.github/workflows/global-news-feed.yml` + `scripts/build_global_news_feed.py` 每日 4 次覆写 `news-latest` Release 资产 `global_news_latest.json`（零 git commit） | 复用阶段 A 日历、`news-latest` 与 `agy2-core` 零改动 |
| **Python 引擎** | `briefing_engine.py`（四层金字塔消息融合 + 持仓官方公告 + G1 双源交叉印证）+ `briefing_scheduler.py` + `/api/v1/briefings/*` 完整上线 | 无需返工 |
| **Rust 引擎** | `agy2-core` 新增 `trade_calendar.rs`、`news_feed.rs`（国内标红源 + `news-latest` 镜像读取 + 持仓公告）、`briefing.rs`、隔夜外盘实时源及 `/api/v1/briefings/*` | 在 `mobile/src-tauri` 暴露极简无头 JNI 入口调用 `briefing.rs` |
| **Windows 桌面** | `tauri-plugin-notification` + 唯一单例长轮询线程拉取本地 sidecar 弹出原生 Toast，托盘菜单直达“今日简报” | 稳定维持 |
| **Web 浏览器** | `BrowserNotificationManager`（用户点击授权 + 30s 轮询 pending + 多标签页幂等去重 + 点击聚焦窗口） | 稳定维持 |
| **Android 手机** | 应用内“今日简报”抽屉秒看三时段完整卡片；升级 `window.AGY2Native` 与现有闹钟支持三时段 + 真实交易日历跳过节假日 | Kotlin `AlarmManager` + `WorkManager` + `BootReceiver` 无头调 JNI 算完直出 `BigTextStyle` 详细摘要 + 省电白名单自检引导 |

---

## 3. 统一数据模型与三时段量化算法规格

### 3.1 核心数据结构：`DailyBriefingCard`（Python 与 Rust 字段 100% 一致）

> **`ledger_id` 解析铁律**：全系统严禁硬编码 `"default"`。所有接口省略 `ledger_id` 时，Python 侧一律解析为 `mlm.get_active_ledger_id()`（实战库默认 `combat_29_funds`，新装空库为 `main_live`），Rust 侧一律解析为 `book.active_ledger_id`（初始 `my_ledger`）。调度器每轮均动态读取当前活跃账本 ID。

```json
{
  "schema_version": "1.0",
  "briefing_id": "2026-12-01:pre_market:main_live",
  "trade_date": "2026-12-01",
  "slot": "pre_market",
  "slot_label": "盘前隔夜简报",
  "ledger_id": "main_live",
  "scope": "portfolio_focused",
  "generated_at": "2026-12-01T08:45:03+08:00",
  "data_quality": "live_verified",
  "is_trade_day": true,
  "has_actionable_signal": false,
  "action_verdict": "INFO_ONLY",
  "headline": "隔夜纳指+0.92%、黄金-0.45%，命中持仓 2 条核心催化",
  "notification_preview": {
    "title": "AGY2 盘前简报 · 12-01",
    "body_masked": "隔夜纳指+0.92%、离岸人民币平稳；命中你持仓的科技与红利赛道 2 条催化，今日量化预期偏暖。",
    "body_full": "隔夜纳指+0.92%、离岸人民币平稳；涉及持仓占比 64.2%，今日量化预期偏暖。"
  },
  "quant_signals": [
    {
      "key": "us_nasdaq",
      "label": "隔夜纳斯达克",
      "value_text": "+0.92%",
      "tone": "positive",
      "is_live": true,
      "impact_note": "关联持仓占比 18.5%（017436 等）"
    }
  ],
  "expectation_check": null,
  "matched_news": [
    {
      "title": "央行今日开展 1200 亿元 7 天期逆回购操作，利率维持 1.50%",
      "time": "09:20:00",
      "source": "wscn_red",
      "source_tier": "L2_red_headline",
      "cross_verified": true,
      "tags": ["宏观流动性"],
      "matched_sectors": ["pure_bond"],
      "related_holdings": ["002351 易方达裕祥回报债券A"],
      "relevance_score": 88,
      "url": ""
    }
  ],
  "holding_notices": [
    {
      "fund_code": "017436",
      "fund_name": "景顺长城纳斯达克科技ETF联接(QDII)E",
      "notice_type": "limit_purchase",
      "title": "关于调整单日单账户大额申购限额至 100 元的公告",
      "date": "2026-12-01"
    }
  ],
  "macro_surprises": [
    {
      "region": "US",
      "indicator": "美国核心 CPI 年率",
      "forecast": "2.6%",
      "actual": "2.6%",
      "surprise_dir": "in_line",
      "released_at": "2026-11-30T21:30:00+08:00"
    }
  ],
  "catalysts_found": true,
  "rule_summary": "模型量化信号显示外盘成长偏暖且国内资金面平稳；快讯命中宏观流动性与科技赛道 2 条催化，建议按既定仓位观察上午量能。",
  "priority_actions": [],
  "stale_reasons": []
}
```

字段枚举约定：
- `slot`: `"pre_market" | "midday" | "pre_close"`
- `scope`: `"portfolio_focused"`（当前账本有有效持仓）| `"market_overview"`（当前账本空仓）
- `data_quality`: `"live_verified"`（当日实时源齐备）| `"partial_live"`（部分外盘或快讯超时，主体估值/核心信号正常）| `"degraded_offline"`（核心行情与快讯均不可用，明确标注不作操作依据）
- `action_verdict`:
  - 盘前 / 午休：`"INFO_ONLY"`（常规简报）| `"RISK_WATCH"`（触发持仓排雷/极端波动关注）
  - 尾盘（`pre_close`）：`"ACTION_REQUIRED"`（含止盈落袋 / 风险减仓 / 核心调仓 / C转A / 尾仓清扫）| `"HOLD_STEADY"`（今日无需操作，继续持有）| `"OFFLINE_HOLD"`（断网降级，暂缓操作）

### 3.2 持仓→赛道/快讯真实键映射规则（严格对齐 `data_loader.py` 14 键）

复用 [data_loader.py](file:///d:/Google/Workspace/Wind/AGY2_FundAdvisory/data_loader.py#L199-L214) 真实的 14 个 `SECTOR_KEYWORD_RULES` 键（及 `_tag_news_item` 产出的 `tags` 列表中的 `"宏观流动性"` 标签），将用户每只市值 `>= 200 元` 的持仓（若全部 `< 200 元` 则取全部持仓）映射到暴露桶，并按市值占比汇总权重 `exposure_weights: Map<sector_key, weight_pct>`：

| 暴露桶 (`bucket_key`) | 严格对应的 `SECTOR_KEYWORD_RULES` 真实键 | 关联基准 / 隔夜实时行情源 |
| :--- | :--- | :--- |
| `csi_300` | `csi_300`, `csi_500`, `csi_1000` | 沪深300 (`1.000300`)、中证500 |
| `dividend_low_vol` | `dividend_low_vol`, `csi_dividend`, `banking_dividend` | 中证红利 (`1.000922`) / 红利低波 (`2.H30269`) |
| `tech_growth` | `star_50`, `semiconductor` | 科创50 (`1.000688`)、隔夜纳指 (`gb_ixic`) |
| `us_global` | `us_sp500_nasdaq` | 隔夜纳指 (`gb_ixic`)、标普500 (`gb_inx`)、离岸人民币 (`fx_susdcnh`) |
| `hk_offshore` | `hstech` | 恒生科技 (`rt_hkHSTECH`)、离岸人民币 (`fx_susdcnh`) |
| `gold_commodity` | `domestic_gold` | 黄金ETF/沪金 (`sh518880` / 东财外盘金价) |
| `bond` | `pure_bond`（外加快讯 `tags` 含 `"宏观流动性"`） | 10Y 中债/美债收益率（湖仓/实算）、国债指数 |
| `consumer_med` | `consumer_liquor`, `pharma_health` | 沪深300 / 对应行业基准 |

> **隔夜外盘统一实时源（禁止静态常数冒充实时）**：
> Python（新增轻函数 `fetch_overnight_live_snapshot`）与 Rust（`live_net.rs` 新增 `fetch_overnight_live_snapshot`）统一并发请求新浪/东财轻接口获取 `gb_ixic`（纳指）、`gb_inx`（标普500）、`rt_hkHSTECH`（恒生科技）、`fx_susdcnh`（离岸人民币）、`sh518880`（黄金代理），每项单独返回 `{ chg_pct, price, trade_date, is_live }`。**严禁沿用 `data_loader.py` 旧 `fetch_macro_cross_market_indicators` 里的硬编码回退常数充当实时盘前信号**——任何拉取失败项直接标记 `is_live: false` 且不计入实时涨跌汇总。

### 3.3 消息源体系：四层金字塔 + G1 双轨全球情报协议

为彻底消除现有 7×24 流水快讯“50 条截断漏掉整晚”“信噪比低”“漏掉持仓基金公告”“单一国内口径受限”“地缘黑天鹅被一刀切”五大隐患，消息采集采用**轨道 A（客户端直连）+ 轨道 B（GitHub Actions 全球情报轨）**双轨并行融合架构：

#### 3.3.1 四层金字塔分级（轨道 A · 客户端本地直连，全部经实测 200 OK）
1. **L1 · 持仓基金官方公告（最高确定性）**：
   - 采用实测验证通过的东财官方 F10 公告接口 `https://api.fund.eastmoney.com/f10/JJGG?fundcode={code}&pageIndex=1&pageSize=6&type=0`（携带 `Referer`，实测 ~250ms；替代在部分 QDII/联接基金上返回空列表的旧 `FundNoticeList.ashx`），并发扫描当前账本核心持仓（市值 Top 10 且 `>= 200 元`）近 24 小时公告；
   - **只保留 4 类高价值事件**：`limit_purchase`（暂停/限购/恢复申购）、`dividend`（分红派息）、`manager_change`（基金经理变更）、`liquidation_risk`（清盘/份额持有人大会/转型预警）；自动剔除例行招募说明书更新、系统维护、季报/年报摘要等程序化公告。
2. **L2 · 标红/焦点要闻源（主力资讯层，实测覆盖 24–31 小时）**：
   - **主源 1 · 东财焦点频道 `getlist_101`（`page=1` + `page=2`）**：实测 190–408ms，两页共 100 条直接覆盖 **31 小时**（彻底解决原 `102` 全部频道仅覆盖 55 分钟的问题）；按需辅以 `getlist_105`（美股）与 `getlist_106`（全球）；
   - **主源 2 · 华尔街见闻全球标红流 `api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&client=pc&limit=40`**：实测 327ms，直接筛取 `score >= 2` 的官方标红重点要闻；
   - **冗余兜底源**：同花顺焦点快讯（`news.10jqka.com.cn/tapp/news/push/stock/`，334ms）+ 富途全球快讯（`news.futunn.com/news-site-api/main/get-flash-list`，927ms）；*(注：财联社旧 `updateTelegraphList` 实测 404 且需签名反爬，已主动弃用)*；
   - **分级放行地缘黑天鹅**：L2 标红/焦点消息**不受**普通 `NEWS_BLACKLIST` 一刀切拦截（当突发地缘冲突引发黄金/美股大波动时如实保留），普通未标红快讯仍严格走黑名单。
3. **L3 · 客观盘面与全球宏观经济日历（预期值 vs 实际公布值）**：
   - **隔夜外盘实时批量**：东财 `push2.eastmoney.com/api/qt/ulist.np/get`（`100.NDX,100.SPX,124.HSTECH,133.USDCNH,101.GC00Y,1.518880`，实测 **57ms** 单次全回），新浪 `hq.sinajs.cn`（151ms）为第二冗余；
   - **全球宏观日历**：华尔街见闻 `api-one-wscn.awtmt.com/apiv1/finance/macrodatas`（实测 **205ms**，含 `importance >= 2` 的中美欧日 CPI/非农/PMI/工业产出预期值与实际公布值），百度 `finance.pae.baidu.com/api/financecalendar`（175ms）与东财 `datacenter-web.eastmoney.com`（249ms）为双备份。
4. **L4 · 普通 7×24 滚动快讯（降级补充）**：仅在午休 `11:35`（盘中 2.5 小时窗口）且 L1/L2 + 轨道 B 命中条目 `< 2` 时启用；新增**个股微噪声过滤器**（剔除“单一个股减持/增持/大宗交易/问询函/券商早报观点/期货主力短线波动”类非行业级流水账）。

#### 3.3.2 轨道 B · GitHub Actions `news-latest` 全球权威情报包（方案 G1 · 全部源经实测 200 OK）
- **生成流水线**：新增 `.github/workflows/global-news-feed.yml` 与 `scripts/build_global_news_feed.py`：
  - **调度时机**：交易日（周一至周五）定时运行 4 次，主动提前避开 GitHub Cron 5–30 分钟抖动：
    - `UTC 22:30`（北京 `06:30`，美股收盘与凌晨美联储决议后）
    - `UTC 00:05`（北京 `08:05`，供 08:45 盘前简报使用）
    - `UTC 03:10`（北京 `11:10`，供 11:35 午休简报使用）
    - `UTC 06:05`（北京 `14:05`，供 14:30 尾盘简报使用）
    - 同时支持 `workflow_dispatch` 手动触发。
  - **零仓库膨胀存储**：严禁向 `master` 产生 `git commit`；仅覆写独立 GitHub Release `news-latest` 下的单一资产 `global_news_latest.json`（`< 40 KB`，`--clobber`）。
  - **实测通过的三大合规海外公开免费源（零付费墙、零 API Key）**：
    1. **海外官方中文央行源**：香港金管局简体中文新闻稿 RSS（`hkma.gov.hk/gb_chi/other-information/rss/rss_press-release.xml`，实测 200 OK）；
    2. **全球重要宏观经济数据（预期值 vs 实际公布值）**：在 GitHub Actions 侧同步归档 `WSCN macrodatas` / 东财财经日历近 24 小时已公布的高星级中美欧日指标 `macro_surprises[]`（`region, indicator, forecast, actual, surprise_dir, released_at`），避免单一客户端受网络波动影响；
    3. **全球主流央行与市场官方英文源结构化标牌**：美联储官方新闻稿与货币政策 RSS（`federalreserve.gov/feeds/press_all.xml` & `press_monetary.xml`，实测 200 OK）、欧洲央行新闻稿 RSS（`ecb.europa.eu/rss/press.html`，实测 200 OK）、CNBC 市场与财经头条 RSS（`search.cnbc.com/.../view.xml?partnerId=wrss01&id=10000664`，实测 200 OK）——由脚本通过确定性财经词典映射为标准中文事件标牌（如 `【美联储·货币政策】`、`【欧洲央行·政策声明】`、`【美股市场要闻】`）+ 对应赛道标签 + 原文链接。*(注：实测 US BLS 返回 403、Yahoo HK 与 BBC 中文 RSS 返回 404、RTHK 证书链异常、MarketWatch 含非财经娱乐噪音，均已主动剔除)*。
- **客户端拉取（零代理探测、零海外直连）、鲜度门禁与双源交叉印证**：
  - **客户端永远不直连海外官网、不做脆弱的代理探测**：所有海外一手 RSS 仅在 GitHub Actions 云端抓取打包；客户端（无论用户是否有海外代理）并发走两条境内可达通道：轨道 A（100% 纯境内源）+ 轨道 B（复用既有 `DATA_LATEST_MIRRORS`：`gh-proxy.com` → `ghfast.top` → `gh-proxy.org` → `github.com`，单跳超时 2.5s，本地缓存 15 分钟）请求 `releases/download/news-latest/global_news_latest.json`；
  - 无代理国内用户通过前 3 个镜像同样 `< 1s` 获得完整全球情报包；极端情况下全部镜像同时失败则无感静默退化为纯轨道 A（内置华尔街见闻全球标红 + 全球宏观日历 + 东财外盘，不报错、不阻塞）；偏好设置提供 `enable_global_intel_pack` 开关（默认 `true`），供纯企业内网用户按需关闭；
  - **鲜度硬红线**：校验 `now - generated_at_utc <= 6 小时`（`freshness_ttl_sec = 21600`）；超时过期时直接弃用轨道 B、无缝回退轨道 A 并在 `stale_reasons` 留痕，绝不拿旧全球消息误导今日；
  - **双源交叉印证加权（Cross-Verification Boost）**：当轨道 A（国内标红）与轨道 B（海外全球源）在相同赛道或宏观主题上同时命中，或存在刚公布的全球宏观超预期数据（`surprise_dir != "in_line"`）时，相关条目附加 `cross_verified = true` 与 `+20` 权重跃升至前列；若某日国内源站临时故障，轨道 B 自动作为完整备用源托底。

### 3.4 时段一：盘前简报（`pre_market`，默认 `08:45`）

1. **量化硬信号层（优先展示）**：
   - 拉取隔夜实时快照（`is_live == true` 才参与涨跌展示）+ 十维模型当前宏观定调（进攻/均衡/防御、最新目标权益仓位）+ **L1 持仓基金近 24 小时官方公告**（限购/分红/换经理/清盘预警）+ **轨道 B 昨夜全球宏观公布值（预期 vs 实际）**。
   - **有持仓模式（`portfolio_focused`）**：优先列出与用户持仓暴露 `>= 5%` 相关的外盘/基准信号与 L1 持仓公告，附“关联持仓占比 XX%”。
   - **空仓模式（`market_overview`）**：列出全市场 4 个核心晴雨表（隔夜纳指/标普、黄金、离岸人民币、当前十维定调与 ERP 股债性价比）+ 全球宏观公布值。
2. **双轨要闻过滤与排序（非大模型）**：
   - 合并轨道 A（L2 标红要闻）与轨道 B（新鲜度 `<= 6h` 的 `global_news_latest.json`），筛选 `[上一交易日 15:00, 当前]` 窗口。
   - **相关性打分公式（0–100）**：
     - 命中“宏观流动性”严格检查 `"宏观流动性" in entry["tags"]`；命中赛道检查 `entry["matched_sectors"]` 与用户暴露桶交集。
     - 有持仓：`score = min(100, round(sum(命中赛道持仓占比 * 80) + (25 if "宏观流动性" in tags else 0) + (15 if L2标红/权威机构 else 0) + (20 if 双源交叉印证 else 0)))`；仅保留 `score >= 25` 条目，按分值降序 + 标题语义相似度/前 12 字去重，取 **Top 3**。
     - 空仓：`score = (40 if "宏观流动性" in tags else 0) + (25 if L2标红/权威机构 else 0) + (20 if 双源交叉印证 else 0) + (15 if 命中核心宽基/外盘赛道 else 0)`，取 **Top 3**。
3. **非大模型汇总规则 + 盘前客观预期锚（`PreMarketAnchor`）**：
   - 根据隔夜实算加权映射分 `overnight_proxy_pct`（仅纳入 `is_live == true` 的外盘因子；有持仓按各桶暴露权重加权，国内纯 A 股桶按十维动量中性 `0.0%` + 汇率情绪小幅修正；空仓按外盘+汇率合成）结合十维方向生成确定性预期锚并原子落盘：
     - `expected_bias`:
       - `bullish`：`overnight_proxy_pct >= +0.45%` 或（十维偏多且 `overnight_proxy_pct >= -0.15%`）
       - `bearish`：`overnight_proxy_pct <= -0.45%` 或（十维偏空且 `overnight_proxy_pct <= +0.15%`）
       - `neutral`：其余区间
     - `expected_band_pct`: `[round(base - half_width, 2), round(base + half_width, 2)]`（`half_width = clamp(0.35 + 0.55 * equity_weight, 0.35, 0.90)`）。
   - 汇总句按固定严谨模板生成：外盘/宏观定调 + L1 持仓公告提示（如有）+ 双轨命中要闻条数与主赛道（若 0 条命中明确写“隔夜无新增持仓突发消息，今日关注开盘后自身趋势与量能”）。

### 3.5 时段二：午休简报（`midday`，默认 `11:35`）

1. **量化硬信号层**：
   - 实时批量拉取（遵守宪法第二条 & 第三条：1 次批量请求、官方实时估值优先、严禁篡改）用户持仓半日估算涨跌幅 `portfolio_midday_chg_pct`（空仓时取沪深300半日涨跌幅 `hs300_chg_pct`）；
   - 拉取上午主要指数（沪深300、科创50、中证红利、恒生科技）涨跌 + 两市半日成交额与涨跌家数情绪；
   - 提取持仓中对组合贡献绝对值最大的 Top 2 领涨/领跌基金（或空仓时的领涨/领跌宽基）。
2. **与预期是否相符合（`expectation_check` 客观核对）**：
   - 优先读取当日 `08:45` 落盘的 `PreMarketAnchor`；若用户上午才开机导致当日无盘前锚，则显式回退为“昨日收盘/十维基线”（`baseline_source = "prev_close_ten_dim_fallback"`），并在界面透明注明“未记录今早盘前锚，已按昨日十维基线对照”。
   - 偏差判定阈值（客观数值，零玄学）：
     - `actual_pct > band_high + 0.35%` -> **`outperformed`（强于预期）**
     - `actual_pct < band_low - 0.35%` -> **`underperformed`（弱于预期）**
     - 其余落在带内或边界 `±0.35%` 内 -> **`aligned`（符合预期）**
   - 输出结构化 `expectation_check` 对象：`{ status, status_label, expected_bias, expected_band_pct, actual_pct, delta_vs_mid_pct, baseline_source, explanation }`。
3. **“为什么涨/跌”的诚实归因规则**：
   - 优先检索 `[09:00, 11:35]` 窗口内 L2 标红要闻 + 轨道 B 上午更新的全球宏观数据（如上午 09:30 中国 PMI/CPI/央行操作）；仅当命中 `< 2` 条时启用 L4 普通 7×24（经过个股微噪声过滤）补充，重点匹配上午异动显著赛道（`|sector_chg| >= 0.80%`）或持仓主暴露赛道，取 Top 2~3 条。
   - **四档诚实归因模板（严格执行底线）**：
     1. **有高相关盘中催化（`score >= 35` 或上午刚公布超预期宏观数据）**：展示模型实算贡献 + 对应要闻/宏观数据原条，结论写“上午波动主要来自【XX 赛道】，盘中同步出现相关催化（见上方原条），具体是否延续需看午后量能”。
     2. **无盘中快讯但高度同步大盘/外盘（组合涨跌与沪深300/隔夜美股同向且偏差 `< 0.5%`）**：`catalysts_found = false`，结论写“**无显著突发消息，主要跟随大盘/隔夜外盘常规联动**”。
     3. **波动极小（`|actual_pct| < 0.30%`）且无催化**：`catalysts_found = false`，结论写“**上午窄幅震荡，无显著突发消息，属常规波动**”。
     4. **显著偏离大盘（`|actual - hs300| >= 0.80%`）且无匹配快讯**：`catalysts_found = false`，结论写“**组合表现显著强于/弱于大盘，但海内外公开要闻未检出明确突发催化，主要归因于【领涨/领跌基金名称】自身板块轮动，切忌情绪化追涨杀跌**”。

### 3.6 时段三：尾盘必达操作简报（`pre_close`，默认 `14:30`，强保证 14:30~14:50）

1. **强制实时拉取与新鲜度门禁**：
   - 在触发时刻执行 `prefetch_batch_fund_quotes`（单次批量 `< 0.5s`）+ 实时指数行情 + 最新十维信号与滞回状态 + `build_cutoff_quick_brief`（复用 [phase2_workflow_engine.py](file:///d:/Google/Workspace/Wind/AGY2_FundAdvisory/phase2_workflow_engine.py#L716-L802)）。
   - 校验估值时间前缀为今日日期；若全部行情拉取失败（断网），输出 `action_verdict = "OFFLINE_HOLD"`，明确提示“当前离线无法获取 14:30 实时估值，今日暂不生成调仓指令，请联网后手动刷新核对”。
2. **三档必达定调（每个交易日必推）**：
   - **`ACTION_REQUIRED`（有实盘动作）**：按优先级聚合最多 3 条动作：① 移动止盈落袋 / 风险红灯降仓 → ② C转A 满 30 天免赎回费置换 → ③ 核心调仓（已通过 `<5pp` 滞回防抖与 7 日惩罚费校验）→ ④ `<200 元` 碎片尾仓清扫。卡片底部附一键跳转“调仓执行”页按钮与 15:00 截止倒计时及确认净值日（T+1 / QDII T+3）。
   - **`HOLD_STEADY`（无动作也必推）**：明确输出“**今日无需操作，继续持有**——当前组合与量化目标仓位偏差在滞回容忍范围内，无止盈或风控红灯触发（15:00 前安心保持不动即可）”。
   - **空仓模式（`market_overview`）**：若当前账本空仓，尾盘简报给出当日市场温度、十维目标建议权益仓位与“是否适合开启首笔定投/建仓”的客观参考（不强迫下单）。

---

## 4. 刷新机制、准确性保障与调度生命周期设计

### 4.1 刷新节律与 FastAPI 生命周期安全

- **平时静默不刷网**：后台调度器仅做纯本地内存时钟比对（每 30 秒检查一次当前北京时间），**不会**在盘中频繁请求东财/新浪接口。
- **锚点按需执行**：仅当满足以下全部条件时触发一次完整拉取与生成：
  1. `preferences.enabled == true` 且 `slots[slot].enabled == true`；
  2. 今日为中国 A 股真实交易日；
  3. 当前时间位于 `[target_time, target_time + catchup_window]`（盘前补发窗至 `09:25`，午休至 `12:35`，尾盘至 `14:55` 绝不超 15:00）；
  4. `<data_dir>/briefings/delivery_state.json` 中尚未为今日该 `briefing_id` 生成过。
- **超时与单次重试**：单源超时 4s、总预算 12s；首次失败则在 90 秒后自动补试 1 次；仍失败则落盘 `degraded_offline` 状态卡片并诚实通知，绝不死循环。
- **优雅启停与单测隔离（[api_server.py](file:///d:/Google/Workspace/Wind/AGY2_FundAdvisory/api_server.py) `_lifespan`）**：
  - `_lifespan` 在 `yield` 前启动 `BriefingScheduler`（当环境变量 `AGY2_DISABLE_BRIEFING_SCHEDULER != "1"` 且未处于 `PYTEST_CURRENT_TEST` 时）；
  - `yield` 后的清理分支调用 `scheduler.stop()` 触发 `threading.Event` 立即退出并 `join(timeout=2.0)`，彻底杜绝测试或进程退出时的后台线程泄漏。

### 4.2 A 股交易日历双端统一打包与路径契约

- **公共包白名单同步**：
  - 在 [remote_bundle_sync.py](file:///d:/Google/Workspace/Wind/AGY2_FundAdvisory/remote_bundle_sync.py) 的 `PUBLIC_BUNDLE_WHITELIST` 中新增 `"cache/cn_trade_dates.json"`（同步更新 [tests/test_phase1_quant_integrity.py](file:///d:/Google/Workspace/Wind/tests/test_phase1_quant_integrity.py) 白名单契约断言）；
  - [scripts/build_daily_public_bundle.py](file:///d:/Google/Workspace/Wind/scripts/build_daily_public_bundle.py) 构建前确保 `data/cache/cn_trade_dates.json` 已更新，将其中的 8 位 `YYYYMMDD` 转为 ISO `YYYY-MM-DD` 写入 `agy2-mobile-compact-v1.tar.gz` 的 `bundle_meta.json`（`schema_version: "1.3"`，`trade_calendar` 保留近 2 年至未来 1 年，体积 `< 8 KB`）；
  - Rust `CompactLakehouse` 字段使用 `#[serde(default)] pub trade_calendar: Vec<String>` 保持向后兼容 1.2 旧包，缺省时退化为“内置 2025–2027 年中国法定节假日表 + 周一至周五工作日规则”。
- **Rust → Kotlin 路径映射契约**：
  - Android 侧 `app.path().app_data_dir()` 与 Kotlin `context.filesDir` 严格等价；
  - Rust `Agy2Engine::from_tar_gz_bytes` 启动及 `update_bundle_bytes` 成功后，原子落盘 `<app_data_dir>/briefings/trade_calendar.json`；
  - Kotlin 侧统一以 `File(context.filesDir, "briefings/trade_calendar.json")` 读取日历，阶段 B 将 `context.filesDir.absolutePath` 作为 `data_dir` 传入 JNI。

### 4.3 本地持久化文件清单（全在 `<data_dir>/briefings/`，全部临时文件 + 原子 `replace`/`rename` 写入）

| 文件路径 | 作用 |
| :--- | :--- |
| `<data_dir>/briefings/preferences.json` | 通知总开关、三时段开关与时间、脱敏开关、空仓市场摘要开关 |
| `<data_dir>/briefings/YYYY-MM-DD.json` | 当日三时段 `DailyBriefingCard` 归档 + `pre_market_anchor`（自动滚动保留最近 30 个交易日） |
| `<data_dir>/briefings/delivery_state.json` | 每个 `briefing_id` 在各通道（`desktop` / `web` / `android`）的已推与已读状态 |
| `<data_dir>/briefings/trade_calendar.json` | （Android 侧由 Rust 同步落盘）供 Kotlin 闹钟与后台 Worker 读取的 A 股交易日历 |

---

## 5. 三端送达实现细节与防冲突设计

### 5.1 Windows 桌面端（阶段 A）

- **依赖与权限**：
  - [desktop/src-tauri/Cargo.toml](file:///d:/Google/Workspace/Wind/desktop/src-tauri/Cargo.toml) 新增：
    - `tauri-plugin-notification = "2"`
    - `ureq = { version = "2", default-features = false, features = ["json"] }`（纯本地 HTTP 长轮询，无 TLS 负担，避免手写 `TcpStream` 解析 chunked JSON）；
  - [desktop/src-tauri/capabilities/default.json](file:///d:/Google/Workspace/Wind/desktop/src-tauri/capabilities/default.json) 追加 `"notification:default"`；
  - [desktop/src-tauri/src/main.rs](file:///d:/Google/Workspace/Wind/desktop/src-tauri/src/main.rs) 注册 `.plugin(tauri_plugin_notification::init())`。
- **桌面环境标识与窗口通信（兼容现有 HTTP 导航架构，无需放宽 Tauri remote IPC 权限）**：
  - `desktop/src-tauri/src/sidecar.rs` 启动 sidecar 时注入环境变量 `AGY2_DESKTOP_SHELL=1`；
  - `api_server.py` 渲染前端首页 HTML 时若检测到 `AGY2_DESKTOP_SHELL=1`，同步注入 `<meta name="agy2-desktop-shell" content="1" />`；前端 `isTauriDesktop()` 据此 100% 可靠识别桌面外壳，绝不依赖 `http://127.0.0.1` 下不可用的 `__TAURI_INTERNALS__`；
  - 托盘右键菜单新增「查看今日简报」，点击后先置顶主窗，再沿用 `main.rs` 现有安全桥接模式调用 `win.eval("window.__AGY2_OPEN_BRIEFING__ && window.__AGY2_OPEN_BRIEFING__()")` 直接展开简报抽屉。
- **唯一单例长轮询线程（防重启竞态 + 测试通知毫秒级响应）**：
  - 在 `main.rs` 的 `setup()` 中仅启动 **1 个**长期运行的 `desktop-briefing-poller` 后台线程（绝不在 `launch_sidecar_async` 内重复 spawn）；
  - 每次循环从 `Arc<Mutex<SidecarManager>>` 读取最新 `(port, auth_token)`（若 `port == 0` 则休眠 2 秒等待就绪），携带 `Host: 127.0.0.1:{port}` 与 `X-AGY2-Token: {auth_token}` 调用 `GET /api/v1/briefings/pending?channel=desktop&wait_sec=25`（后端挂起在 `Event` 上，既零 CPU 空转，又能在定时简报到达或用户点击「发送测试通知」时 `< 100ms` 立即唤醒返回）；
  - 收到待推项后，Rust 直接调 `app.notification().builder().title(...).body(...).show()` 弹出 Windows 原生 Toast，并调用 `POST /api/v1/briefings/ack` 回执（测试通知仅内存消费不写归档）。
  - *能力边界坦诚说明*：`tauri-plugin-notification` v2 在 Windows 桌面端不提供 Toast 点击回调；用户可通过点击系统托盘图标或托盘菜单「查看今日简报」一键打开当日简报抽屉（窗口聚焦时前端自动刷新未读状态）。

### 5.2 Web 浏览器版本（阶段 A）

- **运行环境互斥守卫**：
  - 前端新增 `web/src/utils/browserNotification.ts`：
    - 若检测到 `meta[name="agy2-desktop-shell"][content="1"]`（Windows 桌面端）或 `isAndroidNativeBridgeAvailable()`（检测 `window.AGY2Native`），**强制禁用浏览器通知通道**，杜绝双弹窗；
    - 仅在纯浏览器安全上下文（`localhost` / `127.0.0.1` / `https://` 且 `'Notification' in window`）启用。
- **合规权限申请与测试**：
  - 默认关闭；用户点击设置中「开启浏览器通知」按钮，在点击回调中调用 `Notification.requestPermission()`；
  - 「发送测试通知」在浏览器端直接触发本地 `new Notification(...)` 即时验证（不污染归档）；
  - 针对 `denied` 与非安全 HTTP 远程访问提供清晰解除/限制说明。
- **触发、多标签页幂等去重与点击交互**：
  - 开启后每 30 秒轮询 `GET /api/v1/briefings/pending?channel=web`；
  - 命中待推项时先通过 `localStorage` key `agy2_web_notified:{briefing_id}` 做多标签页防重，再用 `new Notification(title, { body, tag: briefing_id, renotify: false })` 弹出原生浏览器系统通知并调用 `POST /api/v1/briefings/ack`；
  - 点击浏览器通知执行 `window.focus()` 并打开 `BriefingDrawer(card.slot)`。
- **诚实能力说明**：开关下方用 1 行小字说明“浏览器通知需保持至少一个 AGY2 页面标签开启；关闭浏览器后下次打开可在顶部「今日简报」随时补看当日全部归档。”

### 5.3 Android 手机端（阶段 A → 阶段 B）

#### 阶段 A（本阶段先交付）
1. **Rust `agy2-core` 完整对齐**：
   - 新增 `mobile/agy2-core/src/trade_calendar.rs`、`news_feed.rs`（7×24 快讯 + 白/黑名单 + 14 真实赛道键）、`briefing.rs`（三时段事实卡 + 盘前预期锚 + 午休核对 + 尾盘建议）及 `live_net.rs` 隔夜实时源，暴露统一 `/api/v1/briefings/*` 路由。
2. **原生桥 `window.AGY2Native` 与日历三时段闹钟升级（[scripts/patch_android_edge_to_edge.py](file:///d:/Google/Workspace/Wind/scripts/patch_android_edge_to_edge.py) & [web/src/utils/androidNative.ts](file:///d:/Google/Workspace/Wind/web/src/utils/androidNative.ts)）**：
   - 在现有 `window.AGY2Native` 上向下兼容保留 `getCutoffReminder`/`setCutoffReminder`，新增桥方法：
     - `getBriefingScheduleJson(): string` / `setBriefingScheduleJson(json: string): boolean`（同步三时段开关与 HH:MM 时间到 SharedPreferences 并重排闹钟）；
     - `consumePendingBriefingSlot(): string`（读取并清空通知点击带入的 `slot`）；
   - `MainActivity.onCreate` / `onNewIntent` 读取通知 Intent 的 `briefing_slot` extra，注入 `window.__AGY2_PENDING_BRIEFING_SLOT__` 并在页面就绪时调用 `window.__AGY2_OPEN_BRIEFING__?.(slot)`；
   - `CutoffReminderReceiver` 扩展读取 `File(context.filesDir, "briefings/trade_calendar.json")`，在非交易日静默跳过并顺延下一日闹钟；在 `AndroidManifest.xml` 中注入 `RECEIVE_BOOT_COMPLETED` 与 `BootReceiver`，设备重启后自动恢复三时段闹钟。

#### 阶段 B（第二阶段交付：无头 JNI 后台精准内容推送）
1. **Rust 无头 JNI 导出**：
   - `mobile/src-tauri/Cargo.toml` 增加 `[target.'cfg(target_os = "android")'.dependencies] jni = "0.21"`；
   - `mobile/src-tauri/src/lib.rs` 增加 `#[cfg(target_os = "android")]` 导出函数：
     `#[no_mangle] pub extern "system" fn Java_com_agy2_fundadvisory_BriefingBridge_computeBriefingJson(env, _class, data_dir, slot, ledger_id) -> jstring`；
   - 内部直接复用 `SEED_COMPACT_BUNDLE` + `data_dir`（即 `context.filesDir.absolutePath`）中的最新湖仓与账本，不拉起 WebView，1–3 秒内完成联网计算、原子落盘（临时文件 + `rename` 防前台并发撕裂）并返回 `notification_preview` 与 `briefing_id` JSON。
   - **长远资产价值**：该 JNI 边界与未来的独立 Android 原生 Jetpack Compose 仓库 100% 兼容，可直接复用 `libagy2_mobile_lib.so`。
2. **Kotlin `WorkManager` 与展开式通知**：
   - `scripts/patch_android_edge_to_edge.py` 在 `app/build.gradle.kts` 注入 `implementation("androidx.work:work-runtime-ktx:2.9.1")`；
   - Kotlin `BriefingBridge` 显式调用 `System.loadLibrary("agy2_mobile_lib")`（与 `mobile/src-tauri/Cargo.toml` `[lib] name = "agy2_mobile_lib"` 一致）；
   - `AlarmManager` 触发 `BroadcastReceiver` → 立即入队 `OneTimeWorkRequest`（`BriefingWorker`，25s 超时防 ANR）调用 JNI → 用 `NotificationCompat.BigTextStyle()` 弹出可直接下拉阅读完整摘要的脱敏通知，点击携带 `briefing_slot` 直达简报卡；离线失败则温和回退“当前网络受限，点开 AGY2 刷新查看”。
3. **国产 ROM 后台送达自检桥（零强迫）**：
   - `window.AGY2Native` 新增 `getBackgroundReadinessJson()`（返回通知权限、精确闹钟、电池优化忽略 3 项布尔状态）与 `openSystemPermissionSettings(kind: "notification" | "exact_alarm" | "battery")`，由用户自主选择是否放行。

---

## 6. 统一 REST API 契约（Python 与 Rust `agy2-core` 100% 同构）

| 端点 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/api/v1/briefings/today` | `GET` | 可选参数 `ledger_id`（缺省解析为当前活跃账本）；返回 `{ trade_date, is_trade_day, next_slot, unread_count, slots: { pre_market, midday, pre_close }, preferences }` |
| `/api/v1/briefings/generate` | `POST` | 请求体 `{ slot, ledger_id?, force_refresh? }`；立即按需生成/刷新指定时段简报并返回 `DailyBriefingCard` |
| `/api/v1/briefings/history` | `GET` | 参数 `ledger_id?`, `days=7`；返回近 N 个交易日历史三时段归档（便于复盘午休预期核对准确度） |
| `/api/v1/briefings/preferences` | `GET` / `POST` | 读写通知总开关、三时段独立开关与时间（尾盘强校验 `14:30 <= t <= 14:50`）、`mask_amounts_in_notification`、`empty_ledger_market_fallback` |
| `/api/v1/briefings/pending` | `GET` | 参数 `channel=desktop\|web`, `ledger_id?`, `wait_sec=0..25`；返回当前通道尚未送达的当日有效简报（桌面端用 `wait_sec=25` 长轮询，Web 端用 `wait_sec=0` 瞬时轮询） |
| `/api/v1/briefings/ack` | `POST` | 请求体 `{ briefing_id, channel, action: "delivered" \| "read" }`；幂等回执送达或已读状态 |
| `/api/v1/briefings/test` | `POST` | 请求体 `{ channel: "desktop" \| "web" }`；触发一条不写入历史归档的测试通知（桌面端立即唤醒 `pending` 长轮询弹出原生 Toast；Web 端返回预览文案供前端 `new Notification` 弹出） |

> 鉴权与安全：Python 侧沿用既有 `X-AGY2-Token` 本地鉴权中间件与严苛 CORS 白名单；Rust 侧通过 Tauri `agy2_api` 进程内 IPC 路由，无任何公网监听端口。

---

## 7. 前端 UI/UX 交互设计（私行克制风 · 零信息过载）

1. **顶部导航轻入口（[TopBar.tsx](file:///d:/Google/Workspace/Wind/web/src/components/TopBar.tsx)）**：
   - 桌面端在右侧工具组增加一枚克制图标按钮 `Bell`（「今日简报」），仅当当日存在未读简报时显示一枚 `6px` 琥珀色未读圆点（无闪烁动画）；
   - 移动端（`< 768px`）复用已有的 `MoreHorizontal` 折叠菜单收纳「今日简报」，并在更多按钮右上角保留极简未读圆点，保持移动端单行零溢出。
2. **「今日三时段简报抽屉 (`BriefingDrawer.tsx`)」**：
   - 右侧滑出抽屉（移动端全屏 Sheet，已接入 `__AGY2_HANDLE_BACK__` 与 `window.__AGY2_OPEN_BRIEFING__`）；
   - 顶部 3 枚时段切换胶囊：**盘前 `08:45`** / **午休 `11:35`** / **尾盘 `14:30`**（标注已生成/待生成/离线降级状态 + 手动「立即刷新本时段」按钮）；
   - 卡片主体严格按**三层信息视觉分层**：
     - **顶部定调条**：一句话结论 + 数据质量徽章（实时验证 / 离线降级）+ 午休专属的「预期核对徽章（符合 / 强于 / 弱于预期）」；
     - **区块一 · 量化模型硬信号**：2 列紧凑指标网格（外盘/指数/十维/持仓估算涨跌 + 昨夜/上午全球宏观公布值预期对比）；
     - **区块二 · 持仓官方公告与双轨要闻原条**：置顶展示 L1 持仓基金高价值公告（限购/分红/换经理/清盘预警），其下最多 3 条带时间戳、来源分级徽章（`官方公告` / `双源印证` / `全球宏观` / `标红要闻`）与关联持仓标签的客观要闻（无命中时简洁显示“本时段未检出持仓相关突发要闻”）；
     - **区块三 · 规则汇总与动作指引**：1–2 句非大模型客观总结；尾盘有动作时展示精简动作清单 + 「前往调仓执行」跳转按钮；
   - 底部折叠区支持切换「近 7 个交易日归档」快速复盘。
3. **「通知与简报设置」区块（嵌入 [DataCenterModal.tsx](file:///d:/Google/Workspace/Wind/web/src/components/DataCenterModal.tsx) 系统设置页签）**：
   - 总开关 + 盘前/午休/尾盘独立开关与时间选择（尾盘限定 `14:30~14:50`）；
   - 「通知栏隐藏具体金额与盈亏（防旁窥）」开关（**默认开启**）；
   - **环境自适应通道卡片**：
     - **Windows 桌面端**：显示“Windows 系统托盘原生通知 · 运行中” + 「发送测试通知」按钮；
     - **Web 浏览器端**：显示浏览器权限状态（未授权 / 已开启 / 已拦截）+ 「开启浏览器通知」按钮 + 「发送测试通知」按钮 + 标签页保活说明；
     - **Android 手机端**：阶段 A 展示三时段交易日历闹钟开关；阶段 B 升级为“后台精准推送自检（通知 / 精确闹钟 / 省电白名单）”。

---

## 8. 边界条件与失败降级矩阵

| 异常场景 | 期望系统行为 |
| :--- | :--- |
| 周末 / 春节 / 国庆等法定休市日 | 调度器与 Android 闹钟 100% 静默不弹窗；手动打开抽屉时提示“今日为非交易日，以下为最近交易日归档” |
| 用户 10:30 才开机（错过 08:45 补发窗） | 不补弹过期盘前通知；11:35 午休简报无当日盘前锚时显式降级为“昨日十维基线对照”并注明原因 |
| 14:30 断网或东财/天天双源超时 | 90 秒后补试 1 次；仍失败生成 `OFFLINE_HOLD` 降级卡，通知提示“当前离线，暂不构成操作依据”，绝不拿昨日旧净值冒充今日 |
| GitHub `news-latest` 延迟 > 6h 或镜像超时 | 自动判定轨道 B 过期不采信并在 `stale_reasons` 留痕，无缝退化为轨道 A（国内标红源+持仓公告）；反之国内直连受限时轨道 B 自动顶上兜底 |
| 账本为空（0 持仓新用户） | 盘前/午休自动切换 `market_overview` 推全市场宏观与宽基摘要；尾盘给市场温度与定投参考 |
| Windows 桌面端运行中 | 由 `<meta name="agy2-desktop-shell" content="1" />` 自动禁用浏览器 `Notification`，仅由 Rust 托盘长轮询发原生 Toast，杜绝双弹 |
| Windows 托盘重启本地量化引擎 | 唯一单例轮询线程动态读取最新 `(port, auth_token)` 自动无感恢复，不产生僵尸线程 |
| Web 浏览器多标签页同时打开 | `localStorage` 幂等锁 + `Notification.tag = briefing_id`，确保同一时段仅弹 1 条系统通知 |
| 14:30 模型判定无需调仓 | 仍然必达推送 `HOLD_STEADY`：“今日无需操作，继续持有（仓位偏差在滞回容忍内）” |

---

## 9. 验收测试矩阵（严格遵循真实性门禁）

### 阶段 A 验收标准
1. **Python 单元测试（`tests/test_v280_proactive_briefings.py`）**：
   - 验证非交易日（周末 + 春节/国庆日期）调度器 0 触发与 `_lifespan` 退出零线程泄漏；
   - 验证有持仓 vs 空仓（`market_overview`）自动切换、14 真实赛道键相关性排序、`is_live` 外盘门禁与双轨交叉印证加权（`cross_verified`）；
   - 验证 L1 持仓官方公告只放行限购/分红/换经理/清盘 4 类事件并滤除例行招募书更新；验证 L2 标红要闻绕过普通地缘黑名单而 L4 普通快讯严格过滤个股微噪声；
   - 验证 `scripts/build_global_news_feed.py` 产出的 `global_news_latest.json` Schema 合法且客户端对过期（`> 6h`）轨道 B 严格拒收；
   - 验证无催化快讯时强制输出诚实基线句（“无显著突发消息，属常规情绪/跟盘波动”），绝不编造理由；
   - 验证盘前锚落盘 → 午休三态核对（`aligned` / `outperformed` / `underperformed`）及缺失盘前锚时的透明降级；
   - 验证 14:30 必达（`ACTION_REQUIRED`、`HOLD_STEADY`、`OFFLINE_HOLD` 三态）与尾盘时间校验（拒绝 `15:05` 非法配置）；
   - 验证脱敏默认隐藏 `¥` 金额与元数、`pending(wait_sec)` 测试通知立即唤醒与 `ack` 幂等去重；
   - 验证更新 `PUBLIC_BUNDLE_WHITELIST` 后 `test_phase1_quant_integrity.py` 全绿。
2. **Rust `agy2-core` 单测（`cargo test`）**：
   - 验证 `trade_calendar.rs` 节假日识别、`news_feed.rs` 白/黑名单与 14 真实赛道键打标、`briefing.rs` 三时段 JSON Schema 与 Python 100% 字段对齐。
3. **编译与端到端联调**：
   - `desktop/src-tauri` 引入 `tauri-plugin-notification` + `ureq` 后 `cargo check` 通过，真机实测托盘测试 Toast 毫秒级弹出；
   - `web` `npm run build` 零错误，真实浏览器（`1440×900` 与 `390×844`）验收简报抽屉、设置面板、浏览器通知授权与零控制台报错；
   - `mobile/agy2-core` 与 `mobile/src-tauri` 编译检查通过。

### 阶段 B 验收标准
1. Android 多 ABI（`arm64-v8a` / `armeabi-v7a` / `x86_64`）CI 携带 `jni` 依赖与 `WorkManager` 补丁全绿构建；
2. 无头 JNI 验证无 WebView 下 `BriefingBridge.computeBriefingJson`（加载 `agy2_mobile_lib`）在 `< 5s` 内返回合法三时段 JSON 并原子落盘；
3. 真机验证锁屏状态下 `WorkManager` 弹出 `BigTextStyle` 脱敏摘要通知、点击携带 `slot` 直达对应简报卡、`BootReceiver` 重启恢复闹钟与省电白名单自检正常。
