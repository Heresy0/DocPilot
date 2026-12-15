export const roles = { viewer: '只读', editor: '编辑', admin: '管理' };
export type Role = keyof typeof roles;
export interface Library { id: string; name: string; permission: Role }
export const kinds = {
  procurement: '采购合同', service: '服务合同', sales: '销售合同', lease: '租赁合同',
  license: '许可合同', confidentiality: '保密协议', other: '其他',
};
export const topics: Record<string,string> = {
  payment: '付款期限', renewal: '续约', termination: '解除', breach: '违约责任',
  amount: '金额', full_text: '原文检索', other: '其他',
};
export const modes: Record<string,string> = {
  directory: '目录查询', comparison: '条款对比', full_text: '原文检索', analysis: '智能分析',
};
export const states: Record<string,string> = {
  pending: '待处理', queued: '排队中', running: '处理中', ready: '可检索', succeeded: '已完成', failed: '处理失败',
  awaiting_review: '待复核扫描件', current: '当前版本', evidence: '已定位证据',
  insufficient_evidence: '证据不足', not_ready: '无可检索版本',
};
export const stages: Record<string,string> = { parse: '解析', index: '索引', ready: '发布', awaiting_review: '复核扫描件' };
export const fieldLabels = {
  party_a: '甲方', party_b: '乙方', amount: '金额', currency: '币种', signed_on: '签署日期', expires_on: '到期日',
};
export type Fields = Record<keyof typeof fieldLabels, string | null>;
export type Filters = Partial<Record<'kind' | 'party' | 'minimum_amount' | 'currency' | 'expires_from' | 'expires_to', string>>;
export type Kind = keyof typeof kinds;
export interface Contract extends Fields {
  id: string;
  library_id: string;
  number: string;
  title: string;
  kind: Kind;
  current_version_id: string | null;
  current_version_no: number | null;
  latest_version_no: number;
}
export interface Catalog { items: Contract[]; total: number }
export interface TaskState {
  id: string;
  version_id: string;
  status: string;
  stage: string;
  attempts: number;
  last_error: string | null;
}
export interface Version extends Fields {
  id: string;
  number: number;
  filename: string;
  file_format: string;
  created_at: string;
  state: string;
  task: TaskState | null;
  ocr_reviewed_at: string | null;
  field_evidence: Record<string, unknown> | null;
}
export interface Detail extends Contract { versions: Version[] }
export interface Page<T> { items: T[]; next_offset: number | null }
export interface Trace {
  id: string;
  mode: string;
  topics: string[];
  created_at: string;
  offset: number;
  result_count: number;
  elapsed_ms: number;
}
export interface HistoryPage { items: Trace[]; next_before: string | null }
export function traceTitle(t: Trace) {
  return [modes[t.mode] || t.mode, ...t.topics.filter(k => k !== 'full_text').map(k => topics[k] || k)].join(' · ');
}
export interface Selection { id: string; number: string; title: string }
export interface Scope {
  contracts?: Selection[];
  version?: { id: string; number: number };
  filters?: Filters;
  mode?: 'analysis' | 'comparison' | 'full_text';
  previous?: { trace: string; count: number };
}
export function versionPath(id: string, version: string) {
  return `/api/contracts/${id}/versions/${version}`;
}
