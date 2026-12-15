import { invalid } from '../api/client.ts';
import { fieldLabels, type Fields, type Filters } from '../types/contracts.ts';

export const read = (data: FormData, name: string) => String(data.get(name) ?? '').trim();
export function required(data: FormData, name: string, label: string) {
  return read(data, name) || invalid('请填写' + label + '。');
}
export function checkAmount(amount?: string | null, currency?: string | null) {
  if (amount && (!currency || !/^\d{1,16}(?:\.\d{1,2})?$/.test(amount)))
    invalid('金额需为非负数，最多 16 位整数和两位小数，并填写币种。');
  if (currency && !/^[A-Z]{3}$/.test(currency)) invalid('请填写三位字母的币种代码。');
}
export function readFilters(data: FormData) {
  const values: Filters = {};
  for (const key of ['kind','party','minimum_amount','currency','expires_from','expires_to'] as const) {
    const value = read(data, key);
    if (value) values[key] = key === 'currency' ? value.toUpperCase() : value;
  }
  checkAmount(values.minimum_amount, values.currency);
  if (values.expires_from && values.expires_to && values.expires_from > values.expires_to)
    invalid('到期起日须早于或等于到期止日。');
  return values;
}
export function readFields(data: FormData, updating: boolean) {
  const values: Partial<Fields> = {};
  for (const key of Object.keys(fieldLabels) as Array<keyof Fields>) {
    const value = read(data, key);
    if (value || updating) values[key] = (key === 'currency' ? value.toUpperCase() : value) || null;
  }
  checkAmount(values.amount, values.currency);
  if (values.signed_on && values.expires_on && values.signed_on > values.expires_on)
    invalid('到期日须晚于或等于签署日。');
  return values;
}
export function uploadData(data: FormData, maxBytes: number) {
  const file = data.get('file');
  if (!(file instanceof File) || !/^.+\.(pdf|docx)$/i.test(file.name) || file.size === 0)
    invalid('请选择有效的 PDF 或 DOCX 合同原件。');
  if (file.name.length > 240) invalid('文件名最多 240 字。');
  if (file.size > maxBytes) invalid('文件超过上传大小限制，请选择更小的原件。');
  const body = new FormData();
  body.set('file', file);
  body.set('fields', JSON.stringify(readFields(data, false)));
  return body;
}
