import { test } from 'node:test';
import assert from 'node:assert/strict';
import { checkSignature, transfer } from '../src/api/uploads.ts';
import { Client, RequestError } from '../src/api/client.ts';

const file = new File(['%PDF-1'], 'contract.pdf');
const spec = { filename: file.name, size: file.size };
const signal = new AbortController().signal;
const session = { id: 'same', spec, state: 'waiting' };
const receipt = { number: 3, version_id: 'v', task_id: 't', reused: false, current: false };
const accepted = { ...session, state: 'accepted', receipt };

test('single upload checks only the header before reserving a session', async () => {
  await checkSignature(file);
  await checkSignature(new File(['PK\x03\x04contents'], 'contract.DOCX'));
  for (const input of [new File(['wrong content'], 'bad.pdf'), new File(['%PDF-'], 'short.pdf'),
    new File(['%PDF-1'], 'wrong.docx'), new File(['PK\x03\x04data'], 'invalid.zip')])
    await assert.rejects(checkSignature(input), /扩展名/);
});

test('single upload and batch row follow exactly one session through transfer and registration', async () => {
  const seen = [];
  const api = {
    upload: async (path, s, content, progress) => {
      seen.push(path);
      assert.equal(content, file);
      assert.equal(s, signal);
      progress(100);
      return { ...session, state: 'staged' };
    },
    write: async (path, s) => {
      seen.push(path);
      assert.equal(s, signal);
      return accepted;
    },
  };
  const messages = [];
  assert.deepEqual(await transfer(api, signal, session, file, m => messages.push(m)), receipt);
  assert.deepEqual(seen, ['/api/uploads/same/content','/api/uploads/same/submit']);
  assert.match(messages.join(' '), /100%.*已暂存.*登记中/);
  assert.deepEqual(await transfer({}, signal, accepted, null, assert.fail), receipt);
});

test('uncertainty never causes another upload, new operation, or fallback', async () => {
  const paths = [];
  for (const state of ['staged','submitting','unknown']) {
    await assert.rejects(transfer({
      write: async path => { paths.push(path); throw new RequestError(503,'核对'); },
    },signal,{...session,state},null,()=>{}),/核对/);
  }
  assert.deepEqual(paths, Array(3).fill('/api/uploads/same/submit'));
  for (const f of [null,new File(['%PDF-2'],'other.pdf'),new File(['longer..'],file.name)])
    await assert.rejects(transfer({},signal,session,f,assert.fail),/原件/);
  await assert.rejects(transfer({},signal,{...session,state:'quarantined',registration:'quarantined'},null,assert.fail),/隔离/);
});

test('closing during backoff cancels the operation without another attempt', async () => {
  const c = new AbortController();
  let calls = 0;
  const result = transfer({
    write: async () => { calls++; throw new RequestError(429,'繁忙'); },
  },c.signal,{...session,state:'staged'},null,text=>{
    if (text.includes('繁忙')) queueMicrotask(()=>c.abort());
  });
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
