import { useEffect, useRef, useState } from 'react';

interface NumericInputProps {
  value: number;
  onChange: (next: number) => void;
  min?: number;
  max?: number;
  step?: string | number;
  fallback?: number;
  allowDecimal?: boolean;
  className?: string;
  placeholder?: string;
  'aria-label'?: string;
  'data-testid'?: string;
}

/**
 * 自由编辑数字输入框：
 * 输入过程中允许完全清空（""）或输入中间态（如 "0." / 正在键入的大数前缀），绝不中途硬跳回默认值打断输入；
 * 仅在失焦或按回车时才对空值或越界值做温和兜底。
 */
export function NumericInput({
  value,
  onChange,
  min,
  max,
  fallback,
  allowDecimal = true,
  className = '',
  placeholder,
  'aria-label': ariaLabel,
  'data-testid': dataTestId,
}: NumericInputProps) {
  const [draft, setDraft] = useState<string>(() => (Number.isFinite(value) ? String(value) : ''));
  const focusedRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current) {
      setDraft(Number.isFinite(value) ? String(value) : '');
    }
  }, [value]);

  const clampAndCommit = (raw: string) => {
    const trimmed = raw.trim();
    const defVal = fallback ?? min ?? 0;
    if (trimmed === '' || trimmed === '-' || trimmed === '.') {
      setDraft(String(defVal));
      if (defVal !== value) onChange(defVal);
      return;
    }
    let parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      parsed = defVal;
    }
    if (min !== undefined && parsed < min) parsed = min;
    if (max !== undefined && parsed > max) parsed = max;
    setDraft(String(parsed));
    if (parsed !== value) onChange(parsed);
  };

  return (
    <input
      type="text"
      inputMode={allowDecimal ? 'decimal' : 'numeric'}
      value={draft}
      placeholder={placeholder}
      aria-label={ariaLabel}
      data-testid={dataTestId}
      className={className}
      onFocus={() => {
        focusedRef.current = true;
      }}
      onChange={(e) => {
        const nextRaw = e.target.value;
        // 仅允许数字、可选小数点与负号（若允许负数），同时完全允许清空为 ""
        const pattern = allowDecimal ? /^-?\d*\.?\d*$/ : /^-?\d*$/;
        if (nextRaw !== '' && !pattern.test(nextRaw)) return;
        setDraft(nextRaw);
        if (nextRaw === '' || nextRaw === '-' || nextRaw === '.' || nextRaw.endsWith('.')) {
          return;
        }
        const parsed = Number(nextRaw);
        if (!Number.isFinite(parsed)) return;
        if (min !== undefined && parsed < min) return;
        if (max !== undefined && parsed > max) return;
        onChange(parsed);
      }}
      onBlur={() => {
        focusedRef.current = false;
        clampAndCommit(draft);
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          (e.target as HTMLInputElement).blur();
        }
      }}
    />
  );
}
