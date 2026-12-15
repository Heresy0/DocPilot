import test from 'node:test';
import assert from 'node:assert/strict';
import { requestBody, checkResults } from '../src/pages/analysis/request.ts';
import { readFields, readFilters, uploadData } from '../src/utils/fields.ts';
import { locationLabel, termFields } from '../src/types/evidence.ts';
const s = {question:'  付款期限 ',scope:{},library:'',mode:'analysis'};
for (const plan of [false,true]) for (const summary of [false,true]) {
  test('independent Qwen grant ' + JSON.stringify({plan,summary}), () => {
    const payload = requestBody(s,'qwen',{plan,summary});
    assert.equal(!!payload.qwen_plan_consent,plan);
    assert.equal(!!payload.qwen_consent,summary);
    assert.equal(payload.generate,summary);
    for (const mode of ['comparison','full_text']) {
      assert.deepEqual(requestBody({...s,mode},'qwen',{plan,summary}),{question:'付款期限',offset:0});
    }
    assert.deepEqual(requestBody(s,'local',{plan,summary}),{question:'付款期限',offset:0,generate:summary});
    assert.deepEqual(requestBody(s,null,{plan,summary}),{question:'付款期限',offset:0,generate:false});
  });
}
test('paging, including going back, never repeats one-time grants', () => {
  for (const offset of [20,0]) assert.deepEqual(requestBody({...s,planId:'first'},'qwen',undefined,offset),
    {question:'付款期限',offset,generate:false,page_plan_id:'first'});
});
test('history and follow ups are bound to a prior trace, never add filters', () => {
  const scope = {contracts:[{id:'a'}],filters:{currency:'CNY'},previous:{trace:'prior'}};
  assert.deepEqual(requestBody({...s,scope,library:'other'},'qwen',{}),
    {question:'付款期限',offset:0,previous_trace_id:'prior',generate:false});
  assert.throws(() => requestBody({...s,scope:{version:{id:'b'}}},null),/单份合同/);
});
test('reject dangling analysis references and a stuck cursor', () => {
  const data = {scope:{},rows:[],count:0,trace_id:'t',analysis:{citations:[],summary:[{citations:[3]}],comparisons:[],amendments:[],lines:[]}};
  assert.throws(() => checkResults(data,'analysis',0),/引用信息不完整/);
  assert.throws(() => checkResults({...data,next_offset:1},'analysis',1),/未收到完整/);
});
function values(items) {
  const data = new FormData();
  for (const [key,value] of Object.entries(items)) data.set(key,value);
  return data;
}
test('decimal precision, explicit clears and dates', () => {
  const v = values({amount:'9999999999999999.99', currency:'cny'});
  assert.deepEqual(readFields(v,false),{amount:'9999999999999999.99',currency:'CNY'});
  assert.equal(readFields(v,true).party_a,null);
  for (const amount of ['-1','2.001','1e5','10000000000000000']) {
    assert.throws(() => readFields(values({amount,currency:'CNY'}),false),/金额/);
  }
  assert.throws(() => readFilters(values({minimum_amount:'0'})),/币种/);
  assert.throws(() => readFilters(values({expires_from:'2030-01-01',expires_to:'2029-02-01'})),/到期/);
  assert.deepEqual(readFilters(values({number:'1',currency:'usd',party:' A '})),{currency:'USD',party:'A'});
});
test('multipart includes exactly file and fields, validates size and format', () => {
  const file = new File(['pdf'],'test.PDF');
  const body = uploadData(values({file,party_b:' 合成乙方 '}),3);
  assert.deepEqual([...body.keys()],['file','fields']);
  assert.deepEqual(JSON.parse(body.get('fields')),{party_b:'合成乙方'});
  assert.throws(() => uploadData(values({file}),2),/大小限制/);
  assert.throws(() => uploadData(values({file:new File(['x'],'bad.doc')}),2),/有效/);
});
test('PDF and Word anchors and reviewed duration units remain distinct', () => {
  assert.equal(locationLabel({page:2,source_anchor:{kind:'pdf_table',table:1,row:3}}),'第 2 页 · 表 1 第 3 行');
  assert.equal(locationLabel({source_anchor:{kind:'paragraph',paragraph:4,section:['甲','乙']}}),'甲 › 乙 · 第 4 段');
  assert.deepEqual(termFields({period:30,period_unit:'business_day'}),[['期限','30个工作日']]);
});

import {correction} from '../src/utils/corrections.ts';
test('bounded periods and rates, only fields for the requested topic', () => {
  assert.throws(() => correction('payment',values({period:'1'})),/同时/);
  assert.throws(() => correction('renewal',values({notice_unit:'year'})),/同时/);
  assert.throws(() => correction('breach',values({ratio_percent:'100.000001'})),/比例/);
  const data = correction('payment',values({period:'0',period_unit:'calendar_day',notice_unit:'month',ratio_percent:'0.001'}));
  assert.equal(data.period,0);
  assert.equal(data.period_unit,'calendar_day');
  assert.equal('notice_unit' in data,false);
  assert.equal(data.ratio_percent,'0.001');
});
