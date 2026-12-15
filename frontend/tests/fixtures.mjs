// Browser-only synthetic API responses. Vite does not import this directory.
export const library = {id:'10000000-0000-4000-a000-000000000001',name:'验收合同库',permission:'admin'};
export const rows = Array.from({length:21}, (_,i) => ({
  id:'doc-'+i, number:'DEMO-2026-'+(i+1), title:'样本设备采购合同 '+(i+1),
  library_id:library.id, kind:'procurement',current_version_id:'v2',current_version_no:2,latest_version_no:2,
  party_a:'样本甲方有限公司',party_b:'样本乙方有限公司',amount:'123456.00',currency:'CNY',
  signed_on:'2026-01-05',expires_on:'2028-01-05',
}));
export const versions = [2,1].map(number => ({
  ...rows[0],id:'v'+number,number,state:'ready',filename:'设备采购样本 V'+number+'.pdf',file_format:'pdf',created_at:'2026-12-01T00:00:00Z',
}));
export const source = {chunk_id:'chunk-1',text:'验收后 30 个工作日内支付货款。',source_kind:'pdf_text',page:2};
export const hit = {contract_id:rows[0].id,title:rows[0].title,version_id:'v2',version:2,...source};
export function results(n, input) {
  const row = { ...hit, status:'evidence', retrieval_mode:'lexical', summary:{text:source.text}, evidence:[source] };
  const {offset,previous_trace_id} = input;
  return {trace_id:'trace-'+n,scope:{topic:'payment'},rows:[row],count:2,truncated:!offset,next_offset:offset ? null : 1,
    analysis:{
      steps:[{tool:'plan',elapsed_ms:1,source:input.qwen_plan_consent?'qwen':input.page_plan_id?'previous_page':'rules'},
        {tool:'validate',elapsed_ms:52}], page_count:1,
      parents:{},summary:[{text:previous_trace_id?'本页再次核对。':'付款条款原句。',citations:[1]}],
      coverage:[{topic:'payment',count:1}],citations:[{...hit,citation:1,role:'evidence',topic:'payment'}],
      missing:[],changes:[],amendments:[],model:'off',lines:[],comparisons:[],
      totals:{groups:[{currency:'CNY',amount:'246912.00',count:2}],without_amount_or_currency:0},
    }};
}
