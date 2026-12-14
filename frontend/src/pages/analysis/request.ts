import { invalid } from '../../api/client.ts';
import type { Grants, Mode, Results, Search } from '../../types/analysis.ts';

export const routes: Record<Mode, string> = {
  analysis:'/api/contracts/analyze', comparison:'/api/contracts/compare', full_text:'/api/contracts/full-text',
};

// Only this short-lived payload may contain the user's one-off authorizations.
// Neither the Search kept for paging nor a previous trace stores a grant.
export function requestBody(search: Search, provider: string | null, grants?: Grants, offset = 0) {
  const {scope, mode, question, library, planId} = search;
  if (!question.trim() || question.length > 600) invalid('请输入 1 至 600 字的合同问题。');
  if (scope.contracts && (scope.contracts.length < 1 || scope.contracts.length > 100))
    invalid('请指定 1 至 100 份合同。');
  if (scope.version && scope.contracts?.length !== 1) invalid('指定版本仅适用于单份合同。');
  if (scope.previous && mode !== 'analysis') invalid('追问仅支持智能分析。');
  const range = scope.previous ? { previous_trace_id: scope.previous.trace } : {
    ...scope.filters, ...(library && {library_id:library}),
    ...(scope.contracts && {contract_ids:scope.contracts.map(item => item.id)}),
    ...(scope.version && {version_id:scope.version.id}),
  };
  const body = { question:question.trim(), ...range, offset };
  if (mode !== 'analysis') return body;
  if (!grants || planId || offset) return { ...body, generate:false, ...(planId && {page_plan_id:planId}) };
  if (provider === 'qwen') return { ...body, generate:!!grants.summary,
    ...(grants.summary && {qwen_consent:true}), ...(grants.plan && {qwen_plan_consent:true}) };
  return { ...body, generate:provider === 'local' && !!grants.summary };
}

export function checkResults(data: Results, mode: Mode, offset: number): Results {
  if (!data || !data.scope || !Array.isArray(data.rows) || !Number.isInteger(data.count) ||
      (data.next_offset != null && (!Number.isInteger(data.next_offset) || data.next_offset <= offset)) ||
      !data.trace_id || (mode === 'analysis' && !data.analysis)) invalid('未收到完整结果，请重新提交查询。');
  const analysis = data.analysis;
  if (analysis) {
    const ids = new Set(analysis.citations.map(hit => hit.citation));
    const refs = [...analysis.summary, ...analysis.comparisons, ...analysis.amendments].flatMap(s => s.citations);
    refs.push(...analysis.lines.map(line => line.citation));
    if (ids.size !== analysis.citations.length || refs.some(id => !ids.has(id)) ||
        analysis.citations.some(c => !(c.contract_id && c.version_id && c.chunk_id && c.text && Number.isInteger(c.citation))))
      invalid('引用信息不完整，未展示本次结果。请重新核对原文。');
  }
  return data;
}
