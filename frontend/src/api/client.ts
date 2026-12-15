import type { AuthSession, LoginConfig } from '../auth/session.ts';

export interface Config extends LoginConfig {
  base_path: string;
  max_upload_bytes: number;
  analysis_provider: string | null;
}

export class RequestError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function message(error: unknown): string {
  if (error instanceof DOMException && error.name === 'TimeoutError') return '请求超时，请先刷新确认处理结果。';
  if (error instanceof RequestError) return error.message;
  return '无法完成请求，请检查网络与服务状态后重试。';
}
export function invalid(text: string): never { throw new RequestError(0, text); }

export function parseConfig(value: unknown): Config {
  const error = '工作台配置不完整，请联系管理员检查登录地址、客户端与上传上限。';
  if (!value || typeof value !== 'object') invalid(error);
  const c = value as Config;
  if (typeof c.issuer !== 'string' || !URL.canParse(c.issuer)) invalid(error);
  const url = new URL(c.issuer);
  if (url.username || url.password || url.hash || url.search || /[\s\\'";]/.test(c.issuer) ||
      !['http:', 'https:'].includes(url.protocol) || c.issuer.endsWith('/') ||
      typeof c.client_id !== 'string' || !c.client_id.trim() ||
      typeof c.base_path !== 'string' || !/^(\/[\w-]+)*$/.test(c.base_path) ||
      !Number.isSafeInteger(c.max_upload_bytes) || c.max_upload_bytes <= 0 ||
      (c.analysis_provider != null && typeof c.analysis_provider !== 'string')) invalid(error);
  return { issuer: c.issuer, client_id: c.client_id, base_path: c.base_path,
    max_upload_bytes: c.max_upload_bytes, analysis_provider: c.analysis_provider ?? null };
}

export async function loadConfig(): Promise<Config> {
  const response = await fetch('./ui/config', {
    credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) invalid('无法读取登录配置，请稍后重试。');
  const config = parseConfig(await response.json());
  if (location.pathname !== config.base_path + '/') invalid('工作台入口与配置不一致，请从正确的地址打开。');
  return config;
}

const messages: Record<number, string> = {
  401: '登录已过期，请重新登录。',
  403: '账号尚未绑定或缺少权限，请联系管理员。',
  404: '内容不可用或权限已变化，请刷新后重新选择。',
  409: '内容已变化或存在冲突，请刷新后核对。',
  413: '上传内容超出大小限制，请换用更小的文件。',
  422: '提交的条件或字段格式有误，请检查后重试。',
  429: '请求过于频繁，请稍后再试。',
};

async function failure(response: Response) {
  const status = response.status;
  const data = await response.json().catch(() => null);
  const detail = [400, 409, 415, 422].includes(status) && typeof data?.detail === 'string' && data.detail;
  return new RequestError(status, detail || messages[status] || `服务暂时不可用（${status}），请稍后重试。`);
}

export function query(values: object): string {
  const params = new URLSearchParams();
  for (const [key, item] of Object.entries(values)) {
    if (item !== null && item !== '' && item !== undefined) params.set(key, String(item));
  }
  return params.size ? '?' + params : '';
}

type Method = 'GET' | 'PATCH' | 'POST' | 'DELETE' | 'PUT';

export class Client {
  private readonly auth: AuthSession;
  private readonly end: () => void;
  private readonly session: AbortSignal;
  onDenied?: (error: RequestError) => void;

  constructor(auth: AuthSession, session: AbortSignal, expired: () => void) {
    this.auth = auth;
    this.session = session;
    this.end = () => {
      auth.clear();
      expired();
    };
  }

  get<T>(path: string, signal: AbortSignal) { return this.request<T>(path, signal, 'GET'); }
  write<T = void>(path: string, signal: AbortSignal, body?: object, method: Exclude<Method, 'GET'> = 'POST') {
    return this.request<T>(path, signal, method, body);
  }
  file(path: string, signal: AbortSignal) { return this.request<Blob>(path, signal, 'GET', undefined, true); }

  private async request<T>(path: string, signal: AbortSignal, method: Method, data?: object, file = false): Promise<T> {
    if (!/^\/api\/[a-zA-Z0-9/_-]+(?:\?[^#]*)?$/.test(path)) invalid('接口路径无效。');
    const combined = AbortSignal.any([signal, this.session, AbortSignal.timeout(file || method === 'POST' ? 60000 : 20000)]);
    combined.throwIfAborted();
    const token = await this.auth.token().catch(() => {
      if (!this.session.aborted) this.end();
      throw new RequestError(401, messages[401]);
    });
    combined.throwIfAborted();
    const headers = new Headers({ Authorization: `Bearer ${token}` });
    let body: BodyInit | undefined;
    if (data instanceof FormData) body = data;
    else if (data !== undefined) {
      headers.set('Content-Type', 'application/json');
      body = JSON.stringify(data);
    }
    const response = await fetch((this.auth.config.base_path || '') + path, {
      method, headers, body, credentials: 'same-origin', redirect: 'error', cache: 'no-store', signal: combined,
    });
    combined.throwIfAborted();
    if (!response.ok) {
      const error = await failure(response);
      combined.throwIfAborted();
      if (response.status === 401 && token === this.auth.accessToken) this.end();
      if (response.status === 403 || response.status === 404) this.onDenied?.(error);
      throw error;
    }
    const value = response.status === 204 ? undefined : file ? await response.blob() : await response.json();
    combined.throwIfAborted();
    return value as T;
  }
}
