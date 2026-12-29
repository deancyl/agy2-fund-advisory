export type CareContext = 'loading' | 'idle_hold' | 'drawdown_empathy' | 'operation_rebalance';
export type CareToneMode = 'auto' | 'rational' | 'empathic';

export interface CareQuote {
  text: string;
  tag: string;
}

const CARE_STORAGE_KEY = 'agy2_humanistic_care_enabled';
const CARE_EVENT_NAME = 'agy2:humanistic-care-changed';
const CARE_TONE_STORAGE_KEY = 'agy2_care_tone_mode';
const CARE_TONE_EVENT_NAME = 'agy2:care-tone-mode-changed';

export const CARE_QUOTES: Record<CareContext, CareQuote[]> = {
  loading: [
    { text: '基金有风险，投资需谨慎。慢一点，往往比盲目快更稳。', tag: '理性提醒' },
    { text: '投资不是你唯一需要关注的，家庭也同样重要。', tag: '生活温度' },
    { text: '赚钱是为了更好地生活，别让净值波动偷走了眼前的安稳。', tag: '生活温度' },
    { text: '把计算交给纪律与时间，把此刻的温柔留给身边人。', tag: '长期主义' },
    { text: '只用闲钱、绝不加杠杆，是普通家庭穿越一切牛熊的底气。', tag: '底线守护' },
    { text: '市场每天都在喧嚣报价，但你不必每天都向市场交卷。', tag: '长期主义' },
    { text: '好资产需要时间浇灌，频繁换手只会把复利消耗在手续费里。', tag: '定投纪律' },
    { text: '晚上能踏实睡个好觉的仓位，才是真正适合你的好仓位。', tag: '睡得着觉' },
  ],
  idle_hold: [
    { text: '今日无需折腾。把屏幕合上，去陪陪家人、吃顿热饭吧。', tag: '安心持有' },
    { text: '少操作、守纪律，往往就是普通人最容易握住的超额收益。', tag: '长期主义' },
    { text: '没有信号就是最好的信号，耐心等待本身就是一种专业决策。', tag: '定投纪律' },
    { text: '不追高、不恐慌，今天把精力留给工作和生活里的确定性。', tag: '生活温度' },
    { text: '按兵不动往往比盲目调仓更难，能管住手就已经赢过多数人。', tag: '止盈克制' },
    { text: '长期投资像种树，每天拔出来看根长了多少，反而长不大。', tag: '安心持有' },
  ],
  drawdown_empathy: [
    {
      text: '无论你遇到什么样的绝境，想一想家庭——留得青山在，账面浮亏只是暂时的风浪，切忌在情绪最差的一天做出透支生活的决定。',
      tag: '风浪陪伴',
    },
    {
      text: '行情低迷时不妨离开屏幕一会儿，去散步或陪家人聊聊天，不要让红绿数字定义你今天的心情。',
      tag: '风浪陪伴',
    },
    {
      text: '市场总有寒冬，历史上每一次深蹲最终都走出了谷底。守住闲钱底线、绝不借钱翻本，时间终会站在理性这边。',
      tag: '底线守护',
    },
    {
      text: '波动是权益资产获得长期回报的入场券，只要逻辑未破、仓位在承受范围内，就不必在黎明前交出筹码。',
      tag: '长期主义',
    },
    {
      text: '真正的风险不是净值回撤，而是在慌乱中卖在地板上、或超出能力范围重仓。先稳住呼吸，再对照纪律行动。',
      tag: '睡得着觉',
    },
  ],
  operation_rebalance: [
    {
      text: '先卖后买、按步就班，把计算交给量化纪律，把情绪留给生活里的确定性。慢一点，往往比盲目快更稳。',
      tag: '从容执行',
    },
    {
      text: '适度减仓不是否定曾经的好眼光，而是把一部分确定性装进口袋，让剩下的仓位陪你走得更稳更远。',
      tag: '止盈降超配',
    },
    {
      text: '给组合补上纯债安全垫，不是看空未来，而是为了遇到市场颠簸时，晚上依然能踏实睡个好觉。',
      tag: '系好安全带',
    },
    {
      text: '给持仓做减法，也是给注意力做减法。清掉琐碎尾仓，才能把精力留给真正重要的主线与生活。',
      tag: '扫尾轻装',
    },
  ],
};

export function pickCareQuote(context: CareContext, excludeText?: string): CareQuote {
  const pool = CARE_QUOTES[context] || CARE_QUOTES.loading;
  const filtered = excludeText && pool.length > 1 ? pool.filter((q) => q.text !== excludeText) : pool;
  const idx = Math.floor(Math.random() * filtered.length);
  return filtered[idx] || pool[0];
}

export function isHumanisticCareEnabled(): boolean {
  try {
    return window.localStorage.getItem(CARE_STORAGE_KEY) !== '0';
  } catch {
    return true;
  }
}

export function setHumanisticCareEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(CARE_STORAGE_KEY, enabled ? '1' : '0');
    window.dispatchEvent(new CustomEvent(CARE_EVENT_NAME, { detail: enabled }));
  } catch {
    // ignore storage errors
  }
}

export function subscribeHumanisticCare(listener: (enabled: boolean) => void): () => void {
  const handler = (ev: Event) => {
    const custom = ev as CustomEvent<boolean>;
    listener(typeof custom.detail === 'boolean' ? custom.detail : isHumanisticCareEnabled());
  };
  window.addEventListener(CARE_EVENT_NAME, handler);
  return () => window.removeEventListener(CARE_EVENT_NAME, handler);
}

function isValidCareToneMode(value: unknown): value is CareToneMode {
  return value === 'auto' || value === 'rational' || value === 'empathic';
}

export function getCareToneMode(): CareToneMode {
  try {
    const raw = window.localStorage.getItem(CARE_TONE_STORAGE_KEY);
    return isValidCareToneMode(raw) ? raw : 'auto';
  } catch {
    return 'auto';
  }
}

export function setCareToneMode(mode: CareToneMode): void {
  const safeMode: CareToneMode = isValidCareToneMode(mode) ? mode : 'auto';
  try {
    window.localStorage.setItem(CARE_TONE_STORAGE_KEY, safeMode);
    window.dispatchEvent(new CustomEvent(CARE_TONE_EVENT_NAME, { detail: safeMode }));
  } catch {
    // ignore storage errors
  }
}

export function subscribeCareToneMode(listener: (mode: CareToneMode) => void): () => void {
  const handler = (ev: Event) => {
    const custom = ev as CustomEvent<CareToneMode>;
    listener(isValidCareToneMode(custom.detail) ? custom.detail : getCareToneMode());
  };
  window.addEventListener(CARE_TONE_EVENT_NAME, handler);
  return () => window.removeEventListener(CARE_TONE_EVENT_NAME, handler);
}
