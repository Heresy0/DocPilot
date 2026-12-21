// Tokens remain in memory. Only a short-lived PKCE verifier survives the redirect.
export interface LoginConfig {
  issuer: string;
  client_id: string;
  base_path?: string;
}
interface TokenSet {
  access_token: string;
  refresh_token?: string;
  id_token?: string;
}
interface Claims {
  exp: number;
  sub?: string;
  name?: string;
  preferred_username?: string;
}
const PENDING_KEY = "knowledge-workspace-pkce";

export function base64url(bytes: Uint8Array) {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function tokenClaims(token: string): Claims {
  const parts = token.split(".");
  if (parts.length !== 3) throw new Error("请输入完整的 JWT Access Token，且不要包含 Bearer 前缀。");
  try {
    const value = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const claims = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(value.padEnd(Math.ceil(value.length / 4) * 4, "=")), c => c.charCodeAt(0))));
    if (!Number.isFinite(claims.exp) || claims.exp * 1000 <= Date.now()) throw new Error();
    return claims;
  } catch {
    throw new Error("令牌格式无效或已过期，请重新获取 Access Token。");
  }
}

export class AuthSession {
  readonly config: LoginConfig;
  readonly pendingKey: string;
  accessToken: string | null = null;
  refreshToken: string | null = null;
  idToken: string | null = null;
  claims: Claims | null = null;
  refreshing: Promise<string> | null = null;
  private epoch = 0;

  constructor(config: LoginConfig) {
    this.config = config;
    this.pendingKey = PENDING_KEY + (config.base_path || "");
  }

  get authenticated() { return Boolean(this.accessToken); }
  get name() { return this.claims?.name || this.claims?.preferred_username || "已登录用户"; }

  clear() {
    this.epoch += 1;
    this.accessToken = this.refreshToken = this.idToken = this.claims = null;
    this.refreshing = null;
    sessionStorage.removeItem(this.pendingKey);
  }

  useToken(value: string) {
    const token = value.trim().replace(/^Bearer\s+/i, "");
    const claims = tokenClaims(token);
    this.clear();
    this.accessToken = token;
    this.claims = claims; // Display only; the API verifies the signature and permissions.
  }

  applyTokens(data: TokenSet) {
    const claims = tokenClaims(data.access_token || "");
    this.accessToken = data.access_token;
    this.refreshToken = data.refresh_token || this.refreshToken;
    this.idToken = data.id_token || this.idToken;
    this.claims = claims;
  }

  async login() {
    const config = this.config;
    if (!crypto.subtle) throw new Error("企业登录需要 HTTPS 或 localhost / 127.0.0.1 环境。");
    const epoch = this.epoch;
    const verifier = base64url(crypto.getRandomValues(new Uint8Array(48)));
    const state = base64url(crypto.getRandomValues(new Uint8Array(32)));
    const basePath = config.base_path || "";
    const redirect = `${location.origin}${basePath}/`;
    const challenge = base64url(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))));
    if (epoch !== this.epoch) return;
    const url = new URL(`${config.issuer}/protocol/openid-connect/auth`);
    url.search = new URLSearchParams({ client_id: config.client_id, redirect_uri: redirect, response_type: "code", scope: "openid profile", state, code_challenge: challenge, code_challenge_method: "S256" }).toString();
    sessionStorage.setItem(PENDING_KEY + basePath, JSON.stringify({ verifier, state, redirect, created: Date.now() }));
    location.assign(url.href);
  }

  async callback() {
    const params = new URLSearchParams(location.search);
    if (!params.has("code") && !params.has("error")) return false;
    const saved = sessionStorage.getItem(this.pendingKey);
    sessionStorage.removeItem(this.pendingKey);
    history.replaceState({}, "", `${this.config.base_path || ""}/`); // Remove authorization code before other requests.
    let pending;
    try { pending = saved ? JSON.parse(saved) : null; } catch { pending = null; }
    if (!pending || !Number.isFinite(pending.created) || pending.created > Date.now() ||
        !pending.verifier || !pending.state || pending.redirect !== location.origin + (this.config.base_path || "") + "/" ||
        pending.state !== params.get("state") || Date.now() - pending.created > 600000 || (params.has("iss") && params.get("iss") !== this.config.issuer)) {
      throw new Error("登录校验失败或登录请求已过期，请重新登录。");
    }
    if (params.has("error")) throw new Error("企业登录已取消或被拒绝，请重试。");
    const code = params.get("code");
    if (!code) throw new Error("缺少授权码，请重新登录。");
    const epoch = this.epoch;
    const data = await this.exchange({ grant_type: "authorization_code", code, redirect_uri: pending.redirect, code_verifier: pending.verifier });
    if (epoch !== this.epoch) return false;
    this.applyTokens(data);
    return true;
  }

  async exchange(values: Record<string, string>): Promise<TokenSet> {
    const response = await fetch(`${this.config.issuer}/protocol/openid-connect/token`, {
      method: "POST", credentials: "omit", redirect: "error", cache: "no-store", signal: AbortSignal.timeout(20000),
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: this.config.client_id, ...values }),
    });
    if (!response.ok) throw new Error("登录或续期失败，请检查 Keycloak 前端客户端配置后重新登录。");
    return response.json();
  }

  async token(): Promise<string> {
    if (!this.accessToken || !this.claims) throw new Error("请先登录 DocPilot。");
    const remaining = this.claims.exp * 1000 - Date.now();
    if (remaining > 45000) return this.accessToken;
    if (!this.refreshToken) {
      if (remaining > 0) return this.accessToken;
      this.clear();
      throw new Error("访问令牌已过期，请重新登录。");
    }
    if (!this.refreshing) {
      const epoch = this.epoch;
      this.refreshing = this.exchange({ grant_type: "refresh_token", refresh_token: this.refreshToken })
        .then(data => {
          if (epoch !== this.epoch) throw new Error("登录状态已改变。");
          this.applyTokens(data);
          return data.access_token;
        }).catch(error => {
          if (epoch === this.epoch) this.clear();
          throw error;
        }).finally(() => { if (epoch === this.epoch) this.refreshing = null; });
    }
    return this.refreshing;
  }

  logout() {
    const idToken = this.idToken;
    this.clear();
    if (idToken) {
      const url = new URL(`${this.config.issuer}/protocol/openid-connect/logout`);
      url.search = new URLSearchParams({ id_token_hint: idToken, post_logout_redirect_uri: `${location.origin}${this.config.base_path || ""}/` }).toString();
      location.assign(url.href);
    }
  }
}
