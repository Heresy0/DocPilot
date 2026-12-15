import type { Detail, Version } from './contracts.ts';

export interface Anchor {
  kind: string;
  section?: string[];
  paragraph?: number;
  table?: number;
  row?: number;
}
export interface Source {
  text?: string;
  chunk_id?: string;
  source_kind?: string;
  source_anchor?: Anchor | null;
  page?: number | null;
  filename?: string;
}
export interface DocumentRef {
  contract_id: string;
  version_id: string;
  title: string;
  version: number;
  number?: string;
  file_format?: string;
}
export type Evidence = Source & DocumentRef;

export function reference(record: Detail, version: Version, source?: Source): Evidence {
  return { ...source, contract_id: record.id, title: record.title, number: record.number, version_id: version.id,
    version: version.number, filename: version.filename, file_format: version.file_format };
}
export function locationLabel(source: Source) {
  const anchor = source.source_anchor;
  const section = anchor?.section?.length ? anchor.section.join(' › ') + ' · ' : '';
  if (anchor?.kind === 'pdf_table') return `第 ${source.page} 页 · 表 ${anchor.table} 第 ${anchor.row} 行`;
  if (anchor?.kind === 'paragraph') return `${section}第 ${anchor.paragraph} 段`;
  if (anchor?.kind === 'table_row') return `${section}表 ${anchor.table} 第 ${anchor.row} 行`;
  return source.page ? `第 ${source.page} 页` : '原文';
}

export const units: Record<string,string> = {
  day:'天', business_day:'个工作日', calendar_day:'个自然日', month:'个月', year:'年', hour:'小时',
};
export const renewals: Record<string,string> = {automatic:'自动续约', nonautomatic:'不自动续约', agreement:'另行协商'};
export interface Terms {
  stage?: string | null;
  renewal_mode?: string | null;
  notice_period?: number | null;
  notice_unit?: string | null;
  ratio_percent?: string | number | null;
  frequency?: string | null;
  calculation_base?: string | null;
  subject?: string | null;
  action?: string | null;
  condition?: string | null;
  period?: number | null;
  period_unit?: string | null;
}
export interface Clause extends Terms {
  source: Source;
  topic: string;
}
export function termFields(c: Terms) {
  const fields: [string, string][] = [];
  const duration = (n: number, unit?: string | null) => String(n) + (units[unit || ''] || unit || '');
  if (c.stage) fields.push(['阶段',c.stage]);
  if (c.renewal_mode) fields.push(['续约方式',renewals[c.renewal_mode] || c.renewal_mode]);
  if (c.notice_period != null) fields.push(['提前通知',duration(c.notice_period,c.notice_unit)]);
  if (c.ratio_percent != null) fields.push(['比例',(c.frequency === 'day' ? '每日 ' : '') + c.ratio_percent + '%']);
  if (c.calculation_base) fields.push(['计算基数',c.calculation_base]);
  if (c.subject) fields.push(['主体',c.subject]);
  if (c.action) fields.push(['行为',c.action]);
  if (c.condition) fields.push(['条件',c.condition]);
  if (c.period != null) fields.push(['期限',duration(c.period,c.period_unit)]);
  return fields;
}
