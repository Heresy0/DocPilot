import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { descriptor, transfer } from '../src/api/uploads.ts';

const digest = data => createHash('sha256').update(data).digest('hex');
const part = 5 * 1024 * 1024;
const raw = Buffer.concat([Buffer.from('%PDF-1.7\n'),Buffer.alloc(part * 2, 17)]);
const file = new File([raw],'resume.pdf');
const signal = new AbortController().signal;
const spec = { filename:file.name, size:raw.length, sha256:digest(raw) };
const session = {id:'fixed', spec, state:'parts'};
const receipt = { version_id:'vid', number:1 };

test('file selection is bound by its full SHA-256 before asking for missing parts',async()=>{
  assert.deepEqual(await descriptor(file,signal), spec);
  const other=Buffer.from(raw);
  other[other.length-1]++;
  await assert.rejects(transfer({get:assert.fail},signal,session,new File([other],file.name),assert.fail),/内容/);
});
test('only missing slices are sent with their own range and digest, then completed and submitted',async()=>{
  const trace=[];
  const api={
    get:async(path)=>{
      trace.push(path);
      if (!path.endsWith('/parts')) return {...session,state:'accepted',receipt};
      return {size:raw.length,part_bytes:part,sha256:spec.sha256,missing:[2]};
    },
    upload:async(path,s,blob,progress,headers)=>{
      trace.push(path);
      assert.equal(s,signal);
      assert.equal(blob.size,part);
      assert.deepEqual(Buffer.from(await blob.arrayBuffer()),raw.subarray(part,2*part));
      assert.deepEqual(headers,{range:`bytes ${part}-${2*part-1}/${raw.length}`,sha256:digest(raw.subarray(part,2*part))});
      progress(100);
    },
    write:async path=>{
      trace.push(path);
      return path.endsWith('/complete')?{...session,state:'staged'}:{upload_id:'fixed',delegation_id:'g',status_url:'/api/uploads/fixed',registration:'queued'};
    },
  };
  const progress=[];
  assert.deepEqual(await transfer(api,signal,session,file,m=>progress.push(m),true),receipt);
  assert.deepEqual(trace,[...['parts','parts/2','complete','delegation','dispatch'].map(x=>'/api/uploads/fixed/'+x),'/api/uploads/fixed']);
  assert.ok(progress.some(m=>m.includes('100%')));
});
test('pause stops before the next part and a lost merge response needs no local file',async()=>{
  const c=new AbortController();
  const api={
    get:async()=>({size:raw.length,part_bytes:part,sha256:spec.sha256,missing:[1,2,3]}),
    upload:async path=>{assert.ok(path.endsWith('/1')); c.abort();},
    write:assert.fail,
  };
  await assert.rejects(transfer(api,c.signal,session,file,()=>{}),{name:'AbortError'});
  const calls=[];
  assert.deepEqual(await transfer({write:async path=>{
    calls.push(path);
    return {...session,state:'accepted',receipt};
  }},signal,{...session,state:'merging'},null,()=>{}),receipt);
  assert.deepEqual(calls,['/api/uploads/fixed/complete']);
});
