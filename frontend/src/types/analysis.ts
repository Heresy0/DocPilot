import type { Fields, Filters, Scope } from './contracts.ts';
import type { Clause, Evidence, Source } from './evidence.ts';

export type Mode = NonNullable<Scope['mode']>;
export interface Grants { plan?: boolean; summary?: boolean }
export interface Search {
  question: string;
  scope: Scope;
  library: string;
  label: string;
  mode: Mode;
  planId?: string;
}
export interface Amendment {
  id: string;
  editable: boolean;
  topic: string;
  scope_note: string;
  base: Evidence;
  amendment: Evidence;
}
export interface Finding {
  topic?: string;
  status?: string;
  retrieval_mode?: 'lexical' | 'hybrid' | 'none';
  summary?: { text: string; chunk_id?: string } | null;
  clauses?: Clause[];
  evidence?: Source[];
  amendments?: Amendment[];
}
export interface Row extends Finding, Partial<Fields> {
  contract_id: string;
  version_id: string | null;
  title: string;
  number?: string;
  version: number | null;
  context?: (Source & {position:string})[];
  topics?: Finding[];
  reviewed_terms?: { clause: Clause; action: string; citation?: number }[];
}
export interface Citation extends Evidence {
  citation: number;
  role: string;
  topic: string;
}
export interface Step { tool: string; elapsed_ms: number; source?: string }
interface Statement { text: string; citations: number[] }
export interface VersionChange {
  contract_id:string;
  title:string;
  from:number;
  to:number;
  old_version_id:string;
  new_version_id:string;
  counts:Record<'added'|'modified'|'removed',number>;
  term_changes?: {topic:string; kind:'added'|'modified'|'removed'; old:Clause|null; new:Clause|null}[];
}
export interface Analysis {
  steps: Step[];
  citations: Citation[];
  parents: Record<string, { kind:string; count:number; nearby: Source[] }>;
  summary: Statement[];
  missing: {contract_id:string; topic:string; reason:string}[];
  changes: VersionChange[];
  amendments: {scope:string; citations:number[]}[];
  totals: { groups:{currency:string;amount:string;count:number}[]; without_amount_or_currency:number } | null;
  model: string;
  lines: {sentence:string; citation:number}[];
  comparisons: Statement[];
  page_count: number;
  coverage: {topic:string; count:number}[];
}
interface Conditions extends Filters {
  minimum_inclusive?: boolean;
  maximum_amount?: string;
  maximum_inclusive?: boolean;
  reviewed_terms?: {
    days?: number; period_op: string; unit: string;
    renewal_mode?: string; penalty?: string; daily?: boolean; penalty_op: string; sort?: string;
  };
}
export interface Results {
  count: number;
  truncated: boolean;
  next_offset: number | null;
  rows: Row[];
  trace_id: string;
  scope: {party?: string; topic?: string; topics?: string[]; mode?:string; filters?: Conditions};
  filters?: Conditions;
  analysis_mode?: 'model_assisted' | 'extractive' | 'structured';
  analysis?: Analysis;
}
export interface ResultPage {
  data: Results;
  search: Search;
  offset: number;
  back: number[];
}
