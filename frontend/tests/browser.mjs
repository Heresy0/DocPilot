// No network: every browser request, including login, is intercepted here.
// Real Keycloak + file ingestion are covered in the separate isolated smoke.
import { operations } from './operations.mjs';
import { chromium } from 'playwright-core';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const dist = fileURLToPath(new URL('../dist/', import.meta.url));
const origin = 'http://127.0.0.1:28112';
const issuer = 'http://127.0.0.1:28182/realms/browser';
const config = { issuer, client_id:'browser', base_path:'', max_upload_bytes:20971520, analysis_provider:'qwen' };
import { library, results, rows, versions, source, hit } from './fixtures.mjs';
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
  assert(await bad.page.locator('#main.gate').evaluate(el => el.clientHeight === innerHeight));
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
const widths = [320,360,375,390,399,414,430,510,640,768,905,1024,1280,1350,1540];
async function layout(page, name) {
  for (const width of widths) {
    await page.setViewportSize({width,height:width < 760 ? 800 : 900});
    const issues = await page.evaluate(async () => {
      await document.fonts.ready;
      const reading = document.querySelector('#main.result');
      if (reading && reading.scrollWidth > reading.clientWidth + 2) return ['reading pane overflow before frame'];
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return [...document.querySelectorAll('html,body,#main,.welcome,.composer,.conversation,.result-scroll,.content,.table-wrap,.toolbar,.dialog-content,dialog[open],.actions,.section-title,.job-line,.evidence-content')]
        .filter(el => el.clientWidth > 0 && el.scrollWidth - el.clientWidth > 2)
        .map(el => [el.className || el.id || el.tagName, el.scrollWidth-el.clientWidth,
          [...el.children].map(c => [c.className || c.tagName,c.clientWidth,c.scrollWidth])]);
    });
    if (name === 'archive') {
      assert(await page.locator('tbody tr').first().locator('td').evaluateAll(nodes =>
        nodes.length === 7 && nodes.every(cell => cell.getBoundingClientRect().height > 0)), 'hidden fields at ' + width);
    }
    assert.deepEqual(issues, [], name+' '+width+' horizontal overflow '+JSON.stringify(issues));
  }
  await page.setViewportSize({width:1440,height:900});
}
async function core() {
  const calls = [];
  const {page,click,login} = await workspace({api:async (path,req,reply) => {
    const params = new URL(req.url()).searchParams;
    if (path === '/api/contracts') {
      const offset = Number(params.get('offset') || 0);
      await reply({total:rows.length,items:rows.slice(offset,offset+20)});
    } else if (path === '/api/contracts/analyze') {
      const body = req.postDataJSON();
      calls.push(body);
      if (body.question === '拒绝') await reply({detail:'请核对主题'},422);
      else if (body.question === '比较版本差异') {
        const result = results(calls.length,body);
        const previous = {...source,chunk_id:'v1-source',text:'验收后 15 个工作日内支付货款。'};
        result.analysis.changes = [{
          ...hit,from:1,to:2,old_version_id:'v1',new_version_id:'v2',counts:{added:0,removed:0,modified:1},
          term_changes:[{topic:'payment',kind:'modified',
            old:{topic:'payment',period:15,period_unit:'business_day',source:previous},
            new:{topic:'payment',period:30,period_unit:'business_day',source}}],
        }];
        await reply(result);
      }
      else await reply(results(calls.length,body));
    } else if (path === '/api/contracts/compare') {
      const result = results(1,req.postDataJSON());
      delete result.analysis;
      result.analysis_mode = 'extractive';
      await reply(result);
    } else if (path === '/api/contracts/full-text') {
      const result = results(1,req.postDataJSON());
      delete result.analysis;
      result.scope = {mode:'full_text'};
      await reply(result);
    } else if (path === '/api/contracts/doc-0') await reply({...rows[0],versions});
    else if (path.endsWith('/context/chunk-1')) await reply({items:[{text:'完整章节',matched:true}],count:1,next_offset:null});
    else if (path.endsWith('/version-diff')) await reply({
      old_version_id:'v1', new_version_id:'v2',counts:{added:0,removed:0,modified:1},changes:[{kind:'modified',old:[{...source,text:'旧条款'}],new:[source]}],
    });
    else return false;
    return true;
  }});
  await login();
  const question = page.locator('#question');
  await question.waitFor();
  await layout(page,'home');
  await question.fill('比较付款期限');
  async function grant(plan,summary) {
    await click('模型授权');
    const dialog = page.getByRole('dialog');
    for (const [name, checked] of Object.entries({plan,summary})) {
      const box = dialog.locator('input[name='+name+']');
      assert.equal(await box.isChecked(),false);
      if (checked) await box.check();
    }
    await click('确认本次选择');
  }
  await grant(true,true);
  await question.fill('比较付款期限和付款条款');
  await grant(true,false);
  await question.press('Enter');
  await page.getByText('付款条款原句。',{exact:false}).first().waitFor();
  assert.equal(calls[0].qwen_plan_consent,true);
  assert.equal(calls[0].generate,false);
  await layout(page,'result');
  await click('收起原文证据');
  await page.locator('.analysis-line .citation').click();
  await page.locator('.evidence summary').last().click();
  await page.getByText('完整章节').waitFor();
  await click('下一页');
  await page.getByRole('button',{name:'上一页',exact:true,disabled:false}).waitFor();
  assert.equal(calls[1].page_plan_id,'trace-1');
  assert(!('qwen_plan_consent' in calls[1]));
  await question.fill('续约条件呢');
  await grant(false,true);
  await click('提交追问');
  await page.getByText('本页再次核对。',{exact:false}).first().waitFor();
  assert.deepEqual(calls[2],{question:'续约条件呢',previous_trace_id:'trace-2',offset:0,generate:true,qwen_consent:true});
  await click('上一轮');
  await page.setViewportSize({width:390,height:780});
  await page.locator('.analysis-line .citation').click();
  await page.getByRole('dialog').getByText('原文证据',{exact:true}).waitFor();
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1440,height:900});
  await click('新建分析');
  await question.fill('拒绝');
  await grant(true,true);
  await click('提交查询');
  await page.getByText('请核对主题').waitFor();
  await grant(false,false);
  await question.fill('比较版本差异');
  await click('提交查询');
  await page.locator('.change-summary summary').click();
  await page.locator('.change-summary').getByText('V1 原文').click();
  await page.locator('.evidence .excerpt').getByText('验收后 15 个工作日内支付货款。').waitFor();
  await page.locator('.change-summary').getByText('V2 原文').click();
  await page.locator('.evidence .excerpt').getByText(source.text).waitFor();
  await click('新建分析');
  await question.fill('30 个工作日');
  await page.locator('.mode-button').click();
  await page.getByText('精确原文',{exact:false}).click();
  await click('提交查询');
  await page.locator('.literal-hit mark').first().waitFor();
  assert.equal(await page.locator('.literal-hit mark').first().textContent(),'30 个工作日');
  await click('合同档案');
  await page.locator('.archive-link').first().waitFor();
  await layout(page,'archive');
  await page.locator('[data-pick]').first().check();
  await click('下一页');
  await page.locator('[data-pick="doc-20"]').check();
  await click('上一页');
  await page.locator('[data-pick="doc-0"]').waitFor();
  assert(await page.locator('[data-pick="doc-0"]').isChecked());
  await page.locator('.archive-link').first().click();
  await click('版本记录');
  await layout(page,'versions');
  await click('比较版本');
  await page.getByText('旧条款').waitFor();
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await click('比较所选');
  await page.getByText('已选 2 份合同').waitFor();
  await question.fill('比较付款期限');
  await click('提交查询');
  await page.locator('.matrix').waitFor();
  await page.getByText('原文摘录',{exact:true}).waitFor();
  await page.locator('.row-sources summary').click();
  await page.getByText('词法检索',{exact:true}).waitFor();
  await page.close();
}
try {
  await authentication();
  await core();
  await operations(workspace,layout);
  assert.deepEqual(errors, []);
  console.log('Browser checks passed');
} finally { await browser.close(); }
