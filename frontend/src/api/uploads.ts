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
  spec: { filename: string; size: number };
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

export async function transfer(api: Client, signal: AbortSignal, session: Upload, file: File | null,
                               progress: (text: string) => void): Promise<Receipt> {
  const path = '/api/uploads/' + session.id;
  if (session.state === 'waiting') {
    if (!file || file.name !== session.spec.filename || file.size !== session.spec.size)
      invalid('请重新选择清单对应的原件。');
    session = await whenAvailable(signal, () => api.upload<Upload>(path + '/content', signal, file,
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
