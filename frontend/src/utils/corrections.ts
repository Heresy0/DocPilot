import { invalid } from '../api/client.ts';
import type { Terms } from '../types/evidence.ts';

export type TermKey = keyof Terms;
export function termKeys(topic: string): TermKey[] {
  const keys: TermKey[] = ['subject','action','condition','period','period_unit'];
  if (topic === 'renewal') keys.push('renewal_mode');
  if (topic === 'termination' || topic === 'renewal') keys.push('notice_period','notice_unit');
  else if (topic === 'payment' || topic === 'breach') {
    keys.push('ratio_percent','calculation_base',topic === 'payment' ? 'stage' : 'frequency');
  }
  return keys;
}
export function correction(topic: string, data: FormData) {
  const result: Partial<Record<TermKey,string | number | null>> = {};
  for (const key of termKeys(topic)) {
    const value = String(data.get(key) ?? '').trim();
    if (value && (key === 'period' || key === 'notice_period')) {
      if (!/^\d{1,5}$/.test(value)) invalid('期限需为 0 至 99999 的整数。');
      result[key] = Number(value);
    } else {
      if (value && key === 'ratio_percent' && (!/^\d{1,3}(?:\.\d{1,6})?$/.test(value) || Number(value) > 100))
        invalid('比例需在 0 到 100 之间，最多六位小数。');
      result[key] = value || null;
    }
  }
  if ((result.period == null) !== (result.period_unit == null) ||
      (result.notice_period == null) !== (result.notice_unit == null)) invalid('期限数值与单位需要同时填写或同时清空。');
  return result;
}
