// No network: every browser request, including login, is intercepted here.
// Real Keycloak + file ingestion are covered in the separate isolated smoke.
import { chromium } from 'playwright-core';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const dist = fileURLToPath(new URL('../dist/', import.meta.url));
const origin = 'http://127.0.0.1:28112';
const issuer = 'http://127.0.0.1:28182/realms/browser';
const config = { issuer, client_id:'browser', base_path:'', max_upload_bytes:20971520, analysis_provider:'qwen' };
const library = {id:'10000000-0000-4000-a000-000000000001',name:'验收合同库',permission:'admin'};
const browser = await chromium.launch({
  headless:true, executablePath:process.env.CHROME_BIN,
  args:['--disable-background-networking'],
});
const errors = [];
async function workspace(options = {}) {
  const page = await browser.newPage({ viewport:{width:1440,height:900} });
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => errors.push(e.message));
  let ended = false;
  await page.route('**/*', async route => {
    const req = route.request();
    const { origin: host, pathname: path } = new URL(req.url());
    const reply = (json, status = 200) => route.fulfill({status,json,headers:{'Access-Control-Allow-Origin':origin}});
    if (req.url().startsWith(issuer + '/protocol/openid-connect/')) {
      if (path.endsWith('/auth')) {
        const state = new URL(req.url()).searchParams.get('state');
        return route.fulfill({contentType:'text/html', body:`<script>location.replace("${origin}/?state=${state}&code=synthetic")</script>`});
      }
      if (path.endsWith('/token')) {
        const claims = {exp: Math.floor(Date.now()/1000)+300,name:'测试账号'};
        return reply({access_token:'a.'+Buffer.from(JSON.stringify(claims)).toString('base64url')+'.z',id_token:'test'});
      }
      if (path.endsWith('/logout')) {
        ended = true;
        return route.fulfill({contentType:'text/html',body:`<script>location.replace("${origin}/")</script>`});
      }
    }
    if (host === origin) {
      if (path === '/ui/config') return reply(options.config ?? config);
      if (path.startsWith('/api/')) {
        if (!req.headers().authorization?.startsWith('Bearer ')) errors.push('missing bearer');
        const overridden = await options.api?.(path, req, reply, route);
        if (overridden === true) return;
        if (path === '/api/contract-libraries') return reply(options.libs ?? [library], options.status || 200);
        if (path === '/api/contract-query-traces') return reply({items:[],next_before:null});
      }
      if (path === '/' || /^\/assets\/[\w.-]+$/.test(path)) {
        const file = path === '/' ? 'index.html' : path.slice(1);
        return route.fulfill({path:dist + file});
      }
    }
    errors.push('unexpected request ' + path);
    return route.abort();
  });
  await page.goto(origin);
  const click = name => page.getByRole('button',{name, exact:true}).click();
  async function login() {
    await Promise.all([page.waitForURL(url => url.search.includes('code='),{waitUntil:'commit'}), click('企业账号登录')]);
    await page.waitForFunction(() => !location.search);
  }
  return {page, click, login, ended:() => ended};
}

async function authentication() {
  const bad = await workspace({config:{}});
  await bad.page.getByText('重新加载配置').waitFor();
  await bad.page.close();
  const empty = await workspace({libs:[]});
  await empty.login();
  await empty.page.getByText('暂无可访问的合同库').waitFor();
  await empty.page.close();
  const expired = await workspace({status:401});
  await expired.login();
  await expired.page.getByText(/登录已过期/).waitFor();
  await expired.page.close();
  const reader = await workspace({libs:[{...library, permission:'viewer'}]});
  const {page, click} = reader;
  await reader.login();
  await page.getByText('新建分析').waitFor();
  assert.equal(await page.getByText('系统管理').count(),0);
  assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
  await click('收起侧栏');
  await click('展开侧栏');
  await page.setViewportSize({width:375,height:770});
  await click('打开菜单');
  await click('当前账号');
  await click('退出登录');
  await page.getByText('企业账号登录').waitFor();
  assert(reader.ended());
  await page.close();
}
try {
  await authentication();
  assert.deepEqual(errors, []);
  console.log('Browser checks passed');
} finally { await browser.close(); }
