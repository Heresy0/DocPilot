import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex } from '@noble/hashes/utils.js';
import { type Client, invalid, RequestError } from './client.ts';

export interface Receipt {
  contract_id: string;
  version_id: string;
  number: number;
  task_id: string;
  task: string;
  state: string;
  current: boolean;
  reused: boolean;
}
export interface Progress {
  transfer: string;
  registration: string;
  document: string;
}
export interface Upload extends Progress {
  id: string;
  state: string;
  receipt?: Receipt;
  sha256?: string;
  delegation_id?: string;
  spec: { filename: string; size: number; sha256?:string };
}

// Check only the few signature bytes before reserving a new single upload.
// The server still validates the complete original and the DOCX package.
export async function checkSignature(file: File) {
  const signature = /\.pdf$/i.test(file.name) ? '%PDF-' : /\.docx$/i.test(file.name) ? 'PK\x03\x04' : '';
  if (!signature || file.size <= signature.length ||
      String.fromCharCode(...new Uint8Array(await file.slice(0, signature.length).arrayBuffer())) !== signature)
    invalid('文件内容与扩展名不符，请重新选择 PDF 或 DOCX 原件。');
}

// Only the explicit busy response may be retried automatically. Network
// uncertainty must be resolved by reading the original session first.
async function whenAvailable<T>(signal: AbortSignal, request: () => Promise<T>, progress: (text: string) => void) {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    try { return await request(); }
    catch (error) {
      if (!(error instanceof RequestError) || error.status !== 429 || attempt >= 2) throw error;
      progress('服务繁忙，稍后按原操作重试…');
      await new Promise<void>((resolve, reject) => {
        const abort = () => { clearTimeout(timer); reject(signal.reason); };
        const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve(); }, 2000 * (attempt + 1));
        signal.addEventListener('abort', abort, { once: true });
      });
    }
  }
}

const partSize = 5 * 1024 * 1024;
const digests = new WeakMap<Blob,string>();
async function digest(blob: Blob, signal: AbortSignal) {
  signal.throwIfAborted();
  const old = digests.get(blob);
  if (old) return old;
  const h = sha256.create();
  for (let i=0; i<blob.size; i+=1024*1024) {
    signal.throwIfAborted();
    h.update(new Uint8Array(await blob.slice(i,i+1024*1024).arrayBuffer()));
  }
  const hex = bytesToHex(h.digest());
  digests.set(blob,hex);
  return hex;
}

export async function descriptor(file: File, signal: AbortSignal) {
  return {filename:file.name, size:file.size, sha256:await digest(file, signal)};
}

interface Parts { size:number; sha256:string; part_bytes:number; state:string; missing:number[] }

async function resumeParts(api: Client, path: string, signal: AbortSignal, session: Upload, file: File,
                           progress: (text:string) => void) {
  const plan = await api.get<Parts>(path+'/parts',signal);
  if (plan.part_bytes!==partSize || plan.size!==file.size || plan.sha256.toLowerCase()!==session.spec.sha256?.toLowerCase())
    invalid('分片规则已变化，请重新核对会话。');
  const total = Math.ceil(plan.size/partSize);
  if (plan.state!=='merging') {
    let complete = plan.size;
    for (const n of plan.missing) {
      if (!Number.isInteger(n) || n<1 || n>total) invalid('分片编号无效。');
      complete -= Math.min(partSize,plan.size-(n-1)*partSize);
    }
    for (const n of plan.missing) {
      signal.throwIfAborted();
      const start=(n-1)*partSize;
      const blob=file.slice(start,start+partSize);
      const part = {range:`bytes ${start}-${start+blob.size-1}/${file.size}`, sha256:await digest(blob,signal)};
      const show = (pct:number)=> progress(`分片 ${n}/${total} · 已传 ${Math.floor((complete*100+blob.size*pct)/file.size)}%`);
      show(0);
      await whenAvailable(signal,()=>api.upload(path+'/parts/'+n,signal,blob,show,part),progress);
      complete+=blob.size;
    }
  }
  progress('分片已传，正在核验整件摘要…');
  return whenAvailable(signal,()=>api.write<Upload>(path+'/complete',signal),progress);
}

export async function stageFile(api: Client, signal: AbortSignal, session: Upload, file: File | null,
                               progress: (text: string) => void): Promise<Upload> {
  const path = '/api/uploads/' + session.id;
  if (session.state==='merging') {
    progress('正在核对上次合并结果…');
    try {
      session = await whenAvailable(signal,()=>api.write<Upload>(path+'/complete',signal),progress);
    } catch (error) {
      if (!(error instanceof RequestError) || error.status!==409) throw error;
      const current = await whenAvailable(signal,()=>api.get<Upload>(path,signal),progress);
      if (current.id!==session.id || current.state!=='parts' || !session.spec.sha256 ||
          current.spec.sha256!==session.spec.sha256) throw error;
      session = current;
      progress('原分片已失效，正在同一会话中补传…');
    }
  }
  if (session.state === 'waiting' || session.state === 'parts') {
    if (!file || file.name !== session.spec.filename || file.size !== session.spec.size)
      invalid('请重新选择清单对应的原件。');
    if (session.spec.sha256 && await digest(file,signal)!==session.spec.sha256.toLowerCase())
      invalid('原件内容与上次选择不符，请选择同一份原件。');
    session = session.state==='parts' || (session.spec.sha256 && file.size>partSize)
      ? await resumeParts(api,path,signal,session,file,progress)
      : await whenAvailable(signal, () => api.upload<Upload>(path + '/content', signal, file,
      n => progress('上传 ' + n + '%')), progress);
    progress('已暂存');
  }
  return session;
}

interface Decision {
  upload_id: string;
  delegation_id: string;
  registration: string;
  status_url: string;
}

export const registrationLabels: Record<string,string> = {
  queued:'已排队，等待登记', submitting:'正在归档登记', retry:'登记暂时失败，等待自动重试',
  unknown:'正在核对登记结果', paused:'已暂停', blocked:'等待前一版发布', stopped:'授权已停止',
  dead:'已停止自动重试', rejected:'登记未通过', quarantined:'原件已隔离', accepted:'已受理', pending:'待提交',
};

function pause(signal: AbortSignal, ms: number) {
  signal.throwIfAborted();
  return new Promise<void>((resolve,reject)=>{
    const abort=()=>{clearTimeout(timer);reject(signal.reason);};
    const timer=setTimeout(()=>{signal.removeEventListener('abort',abort);resolve();},ms);
    signal.addEventListener('abort',abort,{once:true});
  });
}

// Explicit consent is local to this click. A reload may poll an existing
// dispatch but cannot silently grant another two hours or replay a dead job.
export async function transfer(api: Client, signal: AbortSignal, initial: Upload, file: File | null,
                               progress: (text: string) => void, confirmed = false): Promise<Receipt> {
  let session=await stageFile(api,signal,initial,file,progress);
  const path='/api/uploads/'+session.id;
  const read=()=>whenAvailable(signal,()=>api.get<Upload>(path,signal),progress);
  if (['staged','stopped','dead'].includes(session.state)) {
    if (!confirmed) invalid('请确认本次原件与登记授权后继续。');
    const sha256=session.sha256 || session.spec.sha256;
    if (!sha256 || (session.spec.sha256 && sha256!==session.spec.sha256.toLowerCase()))
      invalid('暂存摘要不一致，请核对原件。');
    const grant=await whenAvailable(signal,()=>api.write<Decision>(path+'/delegation',signal,{confirm:true,sha256}),progress);
    if (grant.upload_id!==session.id || grant.status_url!==path || !grant.delegation_id) invalid('登记授权与上传会话不符。');
    const replay=session.state==='dead';
    progress('已暂存，正在请求排队…');
    const decision=await whenAvailable(signal,()=>api.write<Decision>(path+(replay?'/replay':'/dispatch'),signal,{
      delegation_id:grant.delegation_id, ...(replay?{confirm:true}:{}),
    }),progress);
    if (decision.upload_id!==session.id || decision.delegation_id!==grant.delegation_id || decision.status_url!==path) invalid('请核对原操作结果。');
    progress(registrationLabels[decision.registration] || '正在核对登记结果');
    session=await read();
  }
  let delay=350;
  const started=Date.now();
  while (['queued','submitting','retry','unknown','paused'].includes(session.state)) {
    const late=Date.now()-started>=30000 && session.state==='queued' ? '。等待时间较长，请勿重复上传' : '';
    progress((registrationLabels[session.state] || '等待登记')+late+'。关闭后可在合同详情的「我的上传」中查看进度。');
    await pause(signal,delay);
    delay=Math.min(12000,Math.ceil(delay*1.6));
    session=await read();
  }
  if (session.registration === 'quarantined') invalid('原件校验异常，已隔离，请联系管理员核对。');
  if (session.state !== 'accepted' || !session.receipt) {
    invalid((registrationLabels[session.state] || '待核对')+'，请按原操作重查。');
  }
  return session.receipt;
}

interface Selection { upload_id:string; revision:number; sha256:string }
interface Decisions { items:Decision[]; status_url:string }
export async function dispatchItems(api:Client, signal:AbortSignal, path:string, digest:string,
                                    selected:Selection[], progress:(text:string)=>void, replay=false) {
  if (!selected.length) return;
  const grants=await whenAvailable(signal,()=>api.write<Decisions>(path+'/delegations',signal,{
    digest,confirm:true,items:selected,
  }),progress);
  const ids=new Map(grants.items.map(d=>[d.upload_id,d.delegation_id]));
  if (grants.status_url!==path || grants.items.length!==selected.length || ids.size!==selected.length ||
      new Set(ids.values()).size!==selected.length || selected.some(r=>!ids.get(r.upload_id))) invalid('批次授权与清单不符。');
  const items=selected.map(({upload_id,revision})=>({upload_id,revision,delegation_id:ids.get(upload_id)}));
  const result=await whenAvailable(signal,()=>api.write<Decisions>(path+(replay?'/replay':'/dispatch'),signal,{
    digest,items,...(replay?{confirm:true}:{}),
  }),progress);
  if (result.status_url!==path || result.items.length!==items.length ||
      new Set(result.items.map(d=>d.upload_id)).size!==items.length ||
      result.items.some(d=>!ids.has(d.upload_id) || ids.get(d.upload_id)!==d.delegation_id)) invalid('请重新核对批次进度。');
  progress('排队请求已保存，登记进度以核对结果为准。');
}
