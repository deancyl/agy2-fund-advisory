import { useState, useRef, useEffect } from 'react';
import { HelpCircle } from 'lucide-react';

export interface MetricAuditSpec {
  title: string;
  formula?: string;
  window?: string;
  source?: string;
  note: string;
}

export const METRIC_SPECS: Record<string, MetricAuditSpec> = {
  pcr: {
    title: '风险贡献度 (PCR · Percentage Contribution to Risk)',
    formula: 'PCR_i = w_i · (Σw)_i / (wᵀΣw) × 100%，∑PCR_i = 100%',
    window: '入选基金共同真实复权净值日收益率协方差矩阵 Σ（Ledoit-Wolf 收缩去噪）',
    source: '本地真净值湖仓实算',
    note: '衡量单只基金对组合总方差的实际贡献占比。资金权重低的高波权益可能贡献超 40% 风险，权重高的纯债往往贡献不足 5%。',
  },
  universe_mode: {
    title: '双选基池模式对比（100% 场外开放式基金）',
    formula: '低费指数核心（默认推荐） vs 全市场含主动（可随时 1 键切换）',
    window: '均自动过滤场内 ETF、锁定期基金、暂停申购及超 10 日限购标的',
    source: 'market_lakehouse.py 单源分类池',
    note: '「低费指数核心」：运作费率低（0.15%~0.60%）、无基金经理离职与风格漂移风险，跨周期更省心，但场外海外被动指数偶有限购。「全市场含主动」：额外纳入绩优主动权益、固收+及高限额大厂主动全球 QDII，震荡市弹性更强，但费率偏高（1.2%~1.5%）且需承担风格漂移风险。',
  },
  oos_winrate: {
    title: '严格样本外 OOS & Walk-Forward 盲测',
    formula: '严格前 70% 训练定权 → 零泄露盲测后 30% + 多切点时间截断 Walk-Forward',
    window: '选基与配权阶段物理屏蔽未来净值，仅在未见过的样本外区间实测达标率与正收益比例',
    source: 'portfolio_optimizer & goal_driven_selector v2.2',
    note: '彻底杜绝先用全周期拟合再切尾 30% 的伪 OOS 泄露；注意历史现存基金池仍天然含轻度幸存者偏差，建议配合前瞻实盘审计日志长期验证。',
  },
  rolling_hit: {
    title: '滚动区间触达目标率',
    formula: 'P( max_{t ∈ [0, H]} R(t) ≥ 目标收益 )',
    window: '共同真实复权净值全部可滚动起点（步长 1 个交易日，持有窗口 H = 目标月数 × 21 交易日）',
    source: 'evaluate_goal_achievement 实算',
    note: '统计历史上任意交易日买入，在设定持有期内至少有一次达到目标止盈线的比例；配合期末达标率与 P05 极端底线交叉验证。',
  },
  cond_winrate: {
    title: '同温层条件胜率',
    formula: '5 维宏观特征（ERP / 股债差 / 动量 / 波动 / 利率）高斯核加权历史胜率',
    window: '全周期宏观同温层相似度加权样本',
    source: 'WinRateEngine 5D Gaussian Kernel',
    note: '给予与当前宏观估值温度最相似的历史起点更高权重，避免把大牛市泡沫起点与低估底部起点的历史胜率简单平均。',
  },
  mc_prob: {
    title: '双万次蒙特卡洛前瞻概率',
    formula: '10,000 条 Block Bootstrap（保留厚尾与自相关）+ Student-t 模拟路径',
    window: '前瞻持有窗口 H 交易日，扣除实盘申赎与现金拖累',
    source: 'Goal Solver & ExtremeCycleAnalyzer',
    note: '在无均值回归保守压力假设下，估计未来持有期内触及目标或极端回撤后的修复分布（常规中位 / 保守中位 / P90 极值）。',
  },
  sharpe: {
    title: '风险调整夏普比率 (Sharpe Ratio)',
    formula: 'Sharpe = (年化组合收益 − Rf) / 年化波动率，Rf = 2.0%',
    window: '当前选定回测区间，基于 95% 实盘校准复权净值日收益率',
    source: '本地真净值湖仓实算',
    note: '衡量每承担 1 单位年化波动所获得的超额回报；一般 > 1.0 为优秀，> 1.5 为顶级低波复利特征。',
  },
  bias20: {
    title: 'MA20 均线乖离率 & 交易拥挤度',
    formula: 'Bias20 = (NAV_t / MA20 − 1) × 100%；拥挤度综合量价动量与短期分位 (0~100)',
    window: '近 20 个交易日真实复权净值（全湖仓 266 只真算，零占位）',
    source: 'lookthrough_analyzer.py',
    note: 'Bias20 > +3.5% 且拥挤度 ≥ 55 提示短线过热，建议分批建仓而非一次性追高；Bias20 < 0 且拥挤度 < 50 处于冷清低吸区。',
  },
  cvar99: {
    title: '99% 极端尾部风险 (CVaR 99% / Expected Shortfall)',
    formula: 'CVaR_99 = E[ Loss | Loss ≥ VaR_99 ]（最坏 1% 情景的平均损失）',
    window: 'Block Bootstrap 历史极端危机重采样（2018 / 2020 / 2022 / 2024）',
    source: 'stress_test & ExtremeCycleAnalyzer',
    note: '比传统 VaR 更严谨的一致性风险度量，刻画真正发生黑天鹅踩踏时组合可能承受的平均最大浮亏深度。',
  },
  xirr: {
    title: '资金加权年化收益率 (XIRR)',
    formula: '∑ CF_i / (1 + XIRR)^((d_i − d_0) / 365) = 0',
    window: '精确纳入每一笔买入、定投、赎回与现金分红的时间权重',
    source: 'phase2_workflow_engine · 牛顿迭代+二分求解',
    note: '普通简单收益率会被中途大额加仓/定投严重稀释或扭曲；XIRR 是银行/机构衡量定投族真实赚钱效率的金标准。记录真实交易流水后可零误差核算。',
  },
  trailing_tp: {
    title: '三阶移动止盈与守果雷达',
    formula: '浮盈 ≥ 目标线 (+15%) 且自阶段高点回撤 ≥ 4.5%（满 7 天免惩罚费）→ 触发落袋 1/3',
    window: '结合本地真净值湖仓追踪建仓以来阶段最高净值与当前回撤',
    source: 'phase2_workflow_engine 实算',
    note: '帮场外买基人克服“涨了舍不得卖、跌回原点白坐过山车”的人性弱点：达标后让利润奔跑，高位拐头回撤 4.5% 时分批落袋至中短债安全垫。',
  },
  three_way: {
    title: '收益三归因（大盘行情 + 选基超额 + 买卖操作）',
    formula: '组合总收益 = 市场 Beta + 选基 Alpha + 择时与交易纪律（严格平账）',
    window: '按每只基金实际持有天数对齐对应指数基准与基金复权净值',
    source: 'paper_trading_verifier.py / Rust agy2-core',
    note: '帮你一眼看清赚亏真相：「大盘行情」是市场大势带给你的；「选基超额」是你挑的基金跑赢还是跑输同类指数；「买卖操作」反映追涨杀跌或低吸高抛对收益的真实影响。',
  },
  val_calibration: {
    title: '盘中估值准度自检与自动纠偏',
    formula: '近 60 个交易日自动配对「15:00 盘中估算」与「晚间官方净值」，实算 MAE 与 OLS 仓位斜率',
    window: '纯本机私有台账（永不上传），满 5 个配对日后自动开启诊断与纠偏',
    source: 'valuation_calibration.py / Rust agy2-core',
    note: '官方净值公布后永远原样展示绝不篡改；若某基金因调仓导致盘中估值长期偏高或偏低，系统会自动标星提示并给出校准参考值，避免 14:30 被假估值误导。',
  },
  macro_temp: {
    title: '宏观经济温度计（纯客观官方统计数据）',
    formula: '综合股债性价比 (ERP 35%) + 货币活跃度 (M1-M2 25%) + 制造业 PMI (20%) + 外储与中美利差 (20%)',
    window: '每日自动同步央行/统计局/外管局公开统计与本地国债/估值湖仓',
    source: 'structured_macro_fundamental.py',
    note: '分数越高代表当前股票赔率越划算、资金面越友好；不依赖主观新闻八卦，全部来自可复验的官方结构化数据。',
  },
  paper_ledger: {
    title: '系统策略真账本（C1~C5 模拟实盘验真）',
    formula: '严格用 T-1 日锁定的权重 × T 日官方收盘净值，调仓按 0.12% 申购 + 0.50% 赎回扣费',
    window: '零未来函数，季度迟滞调仓防止频繁换基交手续费',
    source: 'data-latest 每日公开滚动账本',
    note: '不靠口号、拿真账本说话：公开记录系统 5 档标准组合相对沪深 300 的每日真实表现，历史日期只增不改。',
  },
};

interface MetricTooltipProps {
  specKey?: keyof typeof METRIC_SPECS;
  custom?: MetricAuditSpec;
  align?: 'left' | 'right';
}

export function MetricTooltip({ specKey, custom, align = 'left' }: MetricTooltipProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const spec = custom || (specKey ? METRIC_SPECS[specKey] : undefined);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDocDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (!spec) return null;

  return (
    <span ref={wrapRef} className="relative inline-flex items-center align-middle ml-1">
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        onMouseEnter={() => {
          if (typeof window !== 'undefined' && window.matchMedia('(hover: hover)').matches) {
            setOpen(true);
          }
        }}
        onMouseLeave={() => {
          if (typeof window !== 'undefined' && window.matchMedia('(hover: hover)').matches) {
            setOpen(false);
          }
        }}
        aria-label={`查看 ${spec.title} 口径说明`}
        className="inline-flex items-center justify-center p-1.5 -m-1.5 text-slate-400 hover:text-blue-700 transition-colors cursor-pointer"
      >
        <HelpCircle className="w-3.5 h-3.5" />
      </button>
      {open && (
        <div
          role="tooltip"
          onClick={(e) => e.stopPropagation()}
          className={`absolute z-50 top-full mt-1.5 w-[min(18rem,calc(100vw-2rem))] sm:w-80 p-3 rounded-lg bg-[#0A1628] text-slate-100 shadow-xl border border-slate-700 text-left space-y-1.5 fade-in ${
            align === 'right' ? 'right-0' : 'left-0'
          }`}
        >
          <div className="text-[11px] font-bold text-white leading-snug">{spec.title}</div>
          {spec.formula && (
            <div className="px-2 py-1 rounded bg-white/10 font-mono text-[10px] text-sky-200 leading-relaxed break-words">
              {spec.formula}
            </div>
          )}
          <p className="text-[11px] text-slate-300 leading-relaxed">{spec.note}</p>
          {(spec.window || spec.source) && (
            <div className="pt-1.5 border-t border-white/10 text-[10px] text-slate-400 space-y-0.5">
              {spec.window && <div>口径窗口：{spec.window}</div>}
              {spec.source && <div>数据来源：{spec.source}</div>}
            </div>
          )}
        </div>
      )}
    </span>
  );
}
