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

export async function transfer(api: Client, signal: AbortSignal, session: Upload, file: File | null,
                               progress: (text: string) => void): Promise<Receipt> {
  const path = '/api/uploads/' + session.id;
  if (session.state==='merging') {
    progress('正在核对上次合并结果…');
    session = await whenAvailable(signal,()=>api.write<Upload>(path+'/complete',signal),progress);
  } else if (session.state === 'waiting' || session.state === 'parts') {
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
  if (['staged','unknown','submitting'].includes(session.state)) {
    progress(session.state === 'staged' ? '已暂存，登记中…' : '正在核对登记结果…');
    session = await whenAvailable(signal, () => api.write<Upload>(path + '/submit', signal), progress);
  }
  if (session.registration === 'quarantined') invalid('原件校验异常，已隔离，请联系管理员核对。');
  if (session.state !== 'accepted' || !session.receipt) {
    invalid('待核对，请按原操作重查。');
  }
  return session.receipt;
}
