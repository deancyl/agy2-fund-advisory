import React, { useEffect, useState } from 'react';
import { HeartHandshake, RefreshCw } from 'lucide-react';
import {
  CareContext,
  isHumanisticCareEnabled,
  pickCareQuote,
  subscribeHumanisticCare,
} from '../utils/humanisticCare';

interface HumanisticQuoteProps {
  context?: CareContext;
  compact?: boolean;
  allowRefresh?: boolean;
  className?: string;
}

export const HumanisticQuote: React.FC<HumanisticQuoteProps> = ({
  context = 'loading',
  compact = false,
  allowRefresh = false,
  className = '',
}) => {
  const [enabled, setEnabled] = useState<boolean>(() => isHumanisticCareEnabled());
  const [quote, setQuote] = useState(() => pickCareQuote(context));

  useEffect(() => {
    return subscribeHumanisticCare(setEnabled);
  }, []);

  useEffect(() => {
    setQuote(pickCareQuote(context));
  }, [context]);

  if (!enabled) return null;

  if (context === 'drawdown_empathy') {
    return (
      <div
        data-testid="humanistic-drawdown-care"
        className={`rounded-lg border border-amber-200/80 bg-amber-50/60 px-3.5 py-2.5 flex items-start justify-between gap-3 ${className}`}
      >
        <div className="flex items-start gap-2.5 min-w-0">
          <HeartHandshake className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
          <div className="text-[12px] text-amber-950/90 leading-relaxed">
            <span className="inline-block mr-1.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px] font-semibold align-middle">
              {quote.tag}
            </span>
            <span>{quote.text}</span>
          </div>
        </div>
        {allowRefresh && (
          <button
            type="button"
            onClick={() => setQuote((prev) => pickCareQuote(context, prev.text))}
            aria-label="换一句关怀提醒"
            className="shrink-0 min-h-[36px] min-w-[36px] inline-flex items-center justify-center rounded-md text-amber-700 hover:bg-amber-100/80 transition-colors cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    );
  }

  return (
    <div
      data-testid={`humanistic-quote-${context}`}
      className={`inline-flex items-start sm:items-center justify-center gap-1.5 text-left text-slate-500 ${
        compact ? 'text-[11px]' : 'text-[11.5px]'
      } leading-relaxed ${className}`}
    >
      <HeartHandshake className="w-3.5 h-3.5 text-amber-600/80 shrink-0 mt-0.5 sm:mt-0" />
      <span>
        <span className="inline-block mr-1.5 px-1.5 py-0.2 rounded bg-amber-50 border border-amber-200/70 text-amber-700 text-[10px] font-medium align-middle">
          {quote.tag}
        </span>
        <span className="align-middle">{quote.text}</span>
      </span>
      {allowRefresh && (
        <button
          type="button"
          onClick={() => setQuote((prev) => pickCareQuote(context, prev.text))}
          aria-label="换一句"
          className="ml-0.5 p-1 rounded hover:bg-slate-200/60 text-slate-400 hover:text-slate-600 shrink-0 cursor-pointer"
        >
          <RefreshCw className="w-3 h-3" />
        </button>
      )}
    </div>
  );
};
