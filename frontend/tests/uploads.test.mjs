import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkSignature, transfer, dispatchItems } from '../src/api/uploads.ts';
import { Client, RequestError } from '../src/api/client.ts';

const file = new File(['%PDF-1'], 'contract.pdf');
const spec = { filename: file.name, size: file.size };
const signal = new AbortController().signal;
const session = { id: 'same', spec, state: 'waiting' };
const receipt = { number: 3, version_id: 'v', task_id: 't', reused: false, current: false };
const decision={upload_id:'same',delegation_id:'d',status_url:'/api/uploads/same',registration:'queued'};
const accepted = { ...session, state: 'accepted', receipt };

test('single upload checks only the header before reserving a session', async () => {
  await checkSignature(file);
  await checkSignature(new File(['PK\x03\x04contents'], 'contract.DOCX'));
  for (const input of [new File(['wrong content'], 'bad.pdf'), new File(['%PDF-'], 'short.pdf'),
    new File(['%PDF-1'], 'wrong.docx'), new File(['PK\x03\x04data'], 'invalid.zip')])
    await assert.rejects(checkSignature(input), /扩展名/);
});

test('single upload uses one session through transfer, dispatch and acceptance', async () => {
  const seen = [];
  const api = {
    upload: async (path, s, content, progress) => {
      seen.push(path);
      assert.equal(content, file);
      assert.equal(s, signal);
      progress(100);
      return { ...session, state: 'staged',sha256:'a'.repeat(64) };
    },
    get:async path=>{seen.push(path);return accepted;},
    write: async (path, s) => {
      seen.push(path);
      assert.equal(s, signal);
      return decision;
    },
  };
  const messages = [];
  assert.deepEqual(await transfer(api, signal, session, file, m => messages.push(m),true), receipt);
  assert.deepEqual(seen, ['/api/uploads/same/content','/api/uploads/same/delegation','/api/uploads/same/dispatch','/api/uploads/same']);
  assert.match(messages.join(' '), /100%.*已暂存.*已排队/);
  assert.deepEqual(await transfer({}, signal, accepted, null, assert.fail), receipt);
});

test('uncertainty never causes another upload, new operation, or fallback', async () => {
  const paths = [];
  for (const state of ['staged','submitting','unknown','queued','retry']) {
    await assert.rejects(transfer({
      get: async path=>{paths.push(path);throw new RequestError(503,'核对');},
      write: async path => { paths.push(path); throw new RequestError(503,'核对'); },
    },signal,{...session,state,sha256:'a'.repeat(64)},null,()=>{},true),/核对/);
  }
  assert.deepEqual(paths, ['/api/uploads/same/delegation',...Array(4).fill('/api/uploads/same')]);
  for (const f of [null,new File(['%PDF-2'],'other.pdf'),new File(['longer..'],file.name)])
    await assert.rejects(transfer({},signal,session,f,assert.fail),/原件/);
  await assert.rejects(transfer({},signal,{...session,state:'quarantined',registration:'quarantined'},null,assert.fail),/隔离/);
});

test('closing during backoff cancels the operation without another attempt', async () => {
  const c = new AbortController();
  let calls = 0;
  const result = transfer({
    write: async () => { calls++; throw new RequestError(429,'繁忙'); },
  },c.signal,{...session,state:'staged',sha256:'a'.repeat(64)},null,text=>{
    if (text.includes('繁忙')) queueMicrotask(()=>c.abort());
  },true);
  await assert.rejects(result,{name:'AbortError'});
  assert.equal(calls,1);
});

test('expired login stops file transfer before sending and clears the workspace', async () => {
  let expired = 0, cleared = 0;
  const auth = {
    async token() { throw new Error('expired'); },
    clear() { cleared++; },
  };
  const api = new Client(auth, signal, () => expired++);
  const path = '/api/uploads/11111111-1111-4111-8111-111111111111/content';
  await assert.rejects(api.upload(path, signal, file, assert.fail), {status:401});
  assert.equal(expired, 1);
  assert.equal(cleared, 1);
  await assert.rejects(api.upload(path, AbortSignal.abort(), file, assert.fail), {name:'AbortError'});
  assert.equal(expired, 1);
});

test('explicit consent is required for delegation, renewal and dead-letter replay',async()=>{
  for(const state of ['staged','dead','stopped']){
    await assert.rejects(transfer({write:assert.fail},signal,{...session,state},null,assert.fail),/授权/);
  }
});
test('batch uses only the exact confirmed subset and matches grants by ID, never array position',async()=>{
  const selected=[{upload_id:'b',revision:2,sha256:'2'},{upload_id:'a',revision:1,sha256:'1'}];
  const calls=[];
  const api={write:async(path,_signal,body)=>{
    calls.push({path,body});
    return {status_url:'/batch',items:[{upload_id:'a',delegation_id:'d1'},{upload_id:'b',delegation_id:'d2'}]};
  }};
  await dispatchItems(api,signal,'/batch','digest',selected,()=>{});
  assert.deepEqual(calls,[{path:'/batch/delegations',body:{digest:'digest',confirm:true,items:selected}},
    {path:'/batch/dispatch',body:{digest:'digest',items:[{upload_id:'b',revision:2,delegation_id:'d2'},{upload_id:'a',revision:1,delegation_id:'d1'}]}}]);
  await assert.rejects(dispatchItems(api,signal,'/batch','digest',[selected[0]],()=>{}),/清单/);
});

test('a duplicate or reassigned dispatch result cannot confirm a manifest',async()=>{
  const items=[{upload_id:'a',delegation_id:'d1'},{upload_id:'b',delegation_id:'d2'}];
  const selected=items.map(({upload_id})=>({upload_id,revision:2,sha256:'1'.repeat(64)}));
  for (const bad of [[items[0],items[0]],[items[0],{...items[1],delegation_id:'stale'}]]){
    const api={write:async path=>({status_url:'/batch',items:path.endsWith('delegations')?items:bad})};
    await assert.rejects(dispatchItems(api,signal,'/batch','digest',selected,assert.fail),/重新核对/);
  }
});

test('manual replay requires a fresh confirmation and never calls dispatch or submit',async()=>{
  const calls=[];
  const api={
    write:async(path,_signal,body)=>{calls.push({path,body});return decision;},
    get:async()=>accepted,
  };
  const sha256='f'.repeat(64);
  assert.deepEqual(await transfer(api,signal,{...session,state:'dead',sha256},null,()=>{},true),receipt);
  assert.deepEqual(calls,[
    {path:'/api/uploads/same/delegation',body:{confirm:true,sha256}},
    {path:'/api/uploads/same/replay',body:{delegation_id:'d',confirm:true}},
  ]);
});
