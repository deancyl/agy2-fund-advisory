export type CareContext = 'loading' | 'idle_hold' | 'drawdown_empathy';

export interface CareQuote {
  text: string;
  tag: string;
}

const CARE_STORAGE_KEY = 'agy2_humanistic_care_enabled';
const CARE_EVENT_NAME = 'agy2:humanistic-care-changed';

export const CARE_QUOTES: Record<CareContext, CareQuote[]> = {
  loading: [
    { text: '基金有风险，投资需谨慎。慢一点，往往比盲目快更稳。', tag: '理性提醒' },
    { text: '投资不是你唯一需要关注的，家庭也同样重要。', tag: '生活温度' },
    { text: '赚钱是为了更好地生活，别让净值波动偷走了眼前的安稳。', tag: '生活温度' },
    { text: '把计算交给纪律与时间，把此刻的温柔留给身边人。', tag: '长期主义' },
    { text: '只用闲钱、绝不加杠杆，是普通家庭穿越一切牛熊的底气。', tag: '理性提醒' },
    { text: '市场每天都在喧嚣报价，但你不必每天都向市场交卷。', tag: '长期主义' },
  ],
  idle_hold: [
    { text: '今日无需折腾。把屏幕合上，去陪陪家人、吃顿热饭吧。', tag: '安心持有' },
    { text: '投资不是你唯一需要关注的，家庭也同样重要。今日稳稳拿住就好。', tag: '生活温度' },
    { text: '少操作、守纪律，往往就是普通人最容易握住的超额收益。', tag: '长期主义' },
  ],
  drawdown_empathy: [
    {
      text: '无论你遇到什么样的绝境，想一想家庭——留得青山在，账面浮亏只是暂时的风浪，切忌在最难受的一天做出透支生活的决定。',
      tag: '风浪陪伴',
    },
    {
      text: '投资不是你唯一需要关注的，家庭也同样重要。行情低迷时不妨离开屏幕一会儿，陪陪家人或出去走走。',
      tag: '风浪陪伴',
    },
    {
      text: '市场总有寒冬，历史上每一次深蹲最终都走出了谷底。守住生活底线、绝不借钱翻本，时间终会站在理性这边。',
      tag: '底线守护',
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
