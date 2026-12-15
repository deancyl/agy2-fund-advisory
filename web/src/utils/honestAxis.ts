/**
 * AGY2 诚实纵轴比例工具 (v2.8.8)
 *
 * 解决量化红线 #6「买债券把 Y 轴放大 10 倍冒充稳定高频曲线」的视觉错觉：
 * - 当图表数据实际振幅小于 minSpan（净值默认 0.20 即 20% 视野；收益率默认 20 个百分点）时，
 *   以数据中点为轴对称扩展纵轴范围，如实呈现低波/纯债的平缓斜率，并在界面显式告知真实振幅；
 * - 用户可随时一键切换「放大细节」查看微观波动。
 */

export interface HonestAxisResult {
  min: number;
  max: number;
  actualSpan: number;
  actualPctSwing: number;
  isSpanClamped: boolean;
}

export function computeHonestYAxis(
  seriesArrays: Array<Array<number | null | undefined> | undefined>,
  options: {
    unit: 'nav' | 'pct';
    honest: boolean;
    minSpan?: number;
  }
): HonestAxisResult | null {
  let dataMin = Infinity;
  let dataMax = -Infinity;

  for (const arr of seriesArrays) {
    if (!arr || !arr.length) continue;
    for (const v of arr) {
      if (typeof v === 'number' && Number.isFinite(v)) {
        if (v < dataMin) dataMin = v;
        if (v > dataMax) dataMax = v;
      }
    }
  }

  if (!Number.isFinite(dataMin) || !Number.isFinite(dataMax)) {
    return null;
  }

  const actualSpan = Math.max(0, dataMax - dataMin);
  const actualPctSwing =
    options.unit === 'nav'
      ? dataMin > 0
        ? (actualSpan / dataMin) * 100
        : actualSpan * 100
      : actualSpan;

  const minSpan = options.minSpan ?? (options.unit === 'nav' ? 0.2 : 20);
  const needsClamp = actualSpan < minSpan;

  if (options.honest && needsClamp) {
    const mid = (dataMin + dataMax) / 2;
    let lo = mid - minSpan / 2;
    let hi = mid + minSpan / 2;
    if (options.unit === 'nav' && lo < 0) {
      hi += -lo;
      lo = 0;
    }
    const digits = options.unit === 'nav' ? 3 : 1;
    return {
      min: Number(lo.toFixed(digits)),
      max: Number(hi.toFixed(digits)),
      actualSpan,
      actualPctSwing: Number(actualPctSwing.toFixed(1)),
      isSpanClamped: true,
    };
  }

  // 非夹紧模式：保留 8% 上下呼吸边距
  const pad = Math.max(actualSpan * 0.08, options.unit === 'nav' ? 0.005 : 0.5);
  let lo = dataMin - pad;
  const hi = dataMax + pad;
  if (options.unit === 'nav' && lo < 0) lo = 0;
  const digits = options.unit === 'nav' ? 3 : 1;
  return {
    min: Number(lo.toFixed(digits)),
    max: Number(hi.toFixed(digits)),
    actualSpan,
    actualPctSwing: Number(actualPctSwing.toFixed(1)),
    isSpanClamped: false,
  };
}
