// Run with the same playwright-core package and CHROME_BIN as frontend/tests/browser.mjs.
// Every navigation uses an offline file. Screenshots are opt-in with --capture.
const { strict: assert } = require('node:assert');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright-core');

const url = pathToFileURL(join(__dirname,'index.html')).href;
const widths = [320,360,375,389,390,399,414,430,510,550,551,640,760,761,768,905,960,961,1024,1100,1180,1181,1280,1350,1440,1540,1920];
const views = ['home','result','archive','detail','tasks','history','admin'];
const errors = [];
const act = (key,value) => `[data-do="${key}"]` + (value===undefined?'':`[data-v="${value}"]`);
const click = (p,key,value) => p.locator(act(key,value)).first().click();
const count = async (p,selector,n) => assert.equal(await p.locator(selector).count(),n,selector);
const contains = async (p,selector,text) => assert.ok((await p.locator(selector).first().innerText()).includes(text),selector+' lacks '+text);

async function open(p,route) {
  await p.goto('about:blank');
  await p.goto(url+'#'+route);
  await p.waitForSelector(route==='detail'?'dialog.detail[open]':'main.'+route);
  await p.evaluate(()=>document.fonts.ready);
  assert.equal(await p.evaluate(()=>document.fonts.check('14px "Noto Sans SC"')),true);
}
async function checkSize(p,label) {
  const found = await p.evaluate(()=>{
    const items = document.querySelectorAll('html,body,#app,#workspace,#bar,#main,#sidebar,.nav-scroll,.content,.toolbar,.table-wrap,.result-scroll,.result-body,.matrix tr,.fact,.question,.evidence,.paper,.job-line,.progress,.dialog-content,dialog[open],.actions,.composer,.composer-tools,.composer-tools>div,.follow-wrap,.tabs,.archive-table td,.detail-title,.fields-data');
    const overflow = [...items].filter(e=>e.clientWidth>0 && e.scrollWidth-e.clientWidth>1)
      .map(e=>[e.id||e.className||e.tagName,e.clientWidth,e.scrollWidth]);
    const outside = [...document.querySelectorAll('button:not([hidden]),input,select,textarea')].filter(e=>{
      const box=e.getBoundingClientRect();
      return box.width && getComputedStyle(e).visibility!=='hidden' && (box.left < -1 || box.right > innerWidth+1);
    }).map(e=>e.id||e.dataset.do||e.className);
    const ids=[...document.querySelectorAll('[id]')].map(el=>el.id);
    if (ids.length!==new Set(ids).size) overflow.push('duplicate id');
    if (document.querySelector('.matrix') && [...document.querySelectorAll('.matrix td')].some(e=>!e.offsetHeight))
      overflow.push('hidden cell');
    return [...overflow,...outside];
  });
  if (found.length) errors.push(label+' '+JSON.stringify(found));
}
async function layouts(p) {
  for (const route of views) {
    await open(p,route);
    for (const width of widths) {
      await p.setViewportSize({width,height:width>1100?810:844});
      await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      await checkSize(p,route+'@'+width);
      if (route==='result') await count(p,'.evidence',Number(width>1180));
    }
    console.log('Layout',route,widths.length);
  }
}
async function analysisTests(p) {
  await open(p,'home');
  await count(p,'#question',1);
  await click(p,'collapse'); await count(p,'.rail',1);
  await click(p,'collapse');
  await click(p,'mode-menu'); await click(p,'set-mode','compare');
  await count(p,'.consent-button',0);
  await p.fill('#question','付款期限'); await p.press('#question','Enter');
  await count(p,'.matrix tbody tr',10);
  await count(p,'.citation',4);
  await count(p,'#composer',0);
  await click(p,'revise');
  await click(p,'mode-menu'); await click(p,'set-mode','literal');
  await count(p,'.consent-button',0);
  await p.fill('#question','发票');
  await p.press('#question','Enter');
  await count(p,'.literal-hit',4);
  await contains(p,'.literal-hit:last-child','设备采购补充协议');
  assert.equal(await p.locator('.literal-hit mark').count(),4);
  await click(p,'revise');
  await p.fill('#question','<script>0</script>');
  await p.press('#question','Enter');
  await contains(p,'.question','<script>0</script>');
  await count(p,'.empty',1);
  await click(p,'new');
  await p.fill('#question','比较付款和违约责任');
  await click(p,'consent');
  assert.ok(!await p.isChecked('#plan') && !await p.isChecked('#summary'));
  await p.check('#plan'); await click(p,'set-consent');
  await click(p,'consent');
  assert.ok(await p.isChecked('#plan') && !await p.isChecked('#summary'));
  await p.uncheck('#plan'); await p.check('#summary');
  await click(p,'set-consent');
  await click(p,'consent');
  assert.ok(!await p.isChecked('#plan') && await p.isChecked('#summary'));
  await p.check('#plan'); await click(p,'set-consent');
  await p.fill('#question','续约条件');
  await click(p,'consent');
  assert.ok(!await p.isChecked('#plan') && !await p.isChecked('#summary'));
  await p.keyboard.press('Escape');
  await click(p,'scope-menu'); await click(p,'set-scope','buy');
  await click(p,'scope-menu'); await click(p,'pick');
  await p.check('[name=target][value="1"]'); await p.check('[name=target][value="2"]');
  await click(p,'apply-scope');
  await contains(p,'.scope-button','已选 2 份');
  await click(p,'filters');
  await p.fill('[name=min]','200000');
  await p.click('#filter-form button[type=submit]');
  await contains(p,'#form-error','币种');
  await p.fill('[name=currency]','cny'); await p.click('#filter-form button[type=submit]');
  await click(p,'consent'); await p.check('#plan'); await p.check('#summary'); await click(p,'set-consent');
  await p.press('#question','Shift+Enter'); await count(p,'main.home',1);
  await click(p,'consent'); await p.check('#plan'); await p.check('#summary'); await click(p,'set-consent');
  await p.press('#question','Enter');
  await count(p,'.matrix tr',3);
  await click(p,'consent');
  assert.ok(!await p.isChecked('#plan') && !await p.isChecked('#summary'));
  await p.keyboard.press('Escape');
  await p.fill('#question','有什么推荐？'); await p.press('#question','Enter');
  await contains(p,'#layer','没有预设结果');
  await click(p,'example');
  await count(p,'.citation',5); await count(p,'.gap',1);
  await contains(p,'.sum','1,256,000.00');
  await contains(p,'.paper mark','30 个自然日');
  await p.locator('.citation').nth(2).click();
  await contains(p,'.evidence .doc-line','第 18 段');
  await contains(p,'.paper mark','15 个工作日');
  await click(p,'next-cite'); await contains(p,'.paper mark','0.03%');
  await click(p,'prev-cite');
  await click(p,'expand-source'); await contains(p,'dialog .paper','15 个工作日');
  await p.keyboard.press('Escape');
  const download = p.waitForEvent('download');
  await click(p,'download');
  assert.equal((await download).suggestedFilename(),'合成摘录-HT-2026-0127-V2.txt');
  await p.click('.evidence '+act('toggle-evidence')); await count(p,'.evidence',0);
  await p.click('.panel-toggle'); await count(p,'.evidence',1);
  await p.click('.trace summary'); await count(p,'.trace[open]',1);
  await p.fill('#question','续约和解除条件呢？'); await p.press('#question','Enter');
  await contains(p,'article h2','续约条件与解除条件');
  await count(p,'.matrix tbody tr',3); await count(p,'.citation',5);
  await p.fill('#question','付款、违约、续约和解除'); await p.press('#question','Enter');
  await count(p,'.matrix',2);
  await click(p,'previous');
  await contains(p,'article h2','续约条件与解除条件');
  await click(p,'previous');
  await contains(p,'.paper mark','15 个工作日');
  await click(p,'consent');
  assert.ok(!await p.isChecked('#plan') && !await p.isChecked('#summary'));
  await p.keyboard.press('Escape');
  await click(p,'page','history'); await click(p,'trace','2');
  await click(p,'trace-follow'); await contains(p,'.fixed-scope','V2');
  await count(p,'.scope-button',0); await count(p,'.filters-button',0);
  await p.fill('#question','付款期限'); await p.press('#question','Enter');
  await contains(p,'.paper mark','45 个自然日');
  await count(p,'.matrix tbody tr',1);
  console.log('Analysis, consent, scopes, history and citations OK');
}

async function recordTests(p) {
  await open(p,'archive');
  await p.check('#all'); await count(p,'tr.picked',7);
  await click(p,'paginate','1'); await count(p,'tr.picked',0);
  await p.check('[data-pick="8"]'); await contains(p,'#batch','8');
  await click(p,'paginate','0'); await count(p,'tr.picked',7);
  assert.ok(await p.isChecked('#all'));
  await click(p,'unpick');
  await p.selectOption('#archive-kind','服务');
  await count(p,'tbody tr',2);
  await click(p,'reset-archive');
  await p.fill('#number','HT-2026-0128'); await p.press('#number','Enter');
  await count(p,'tbody tr',1);
  await click(p,'detail','1');
  await click(p,'diff'); await contains(p,'#overlay .before','45 个自然日');
  await contains(p,'#overlay .after','30 个自然日');
  await p.keyboard.press('Escape');
  await click(p,'detail-tab','版本记录'); await count(p,'.version-line',3);
  await click(p,'detail-tab','结构化字段'); await click(p,'review-clause','0');
  await p.selectOption('#decision','reject'); await p.keyboard.press('Escape');
  await click(p,'detail-tab','补充协议'); await click(p,'history-ref','0');
  await contains(p,'#overlay .paper','30 个自然日');
  await p.keyboard.press('Escape'); await p.keyboard.press('Escape');
  await count(p,'dialog[open]',0);
  await click(p,'reset-archive');
  await p.check('[data-pick="1"]'); await p.check('[data-pick="3"]');
  await click(p,'compare-picked'); await count(p,'.matrix tbody tr',2);
  await click(p,'page','archive'); await count(p,'tr.picked',2);
  await click(p,'library','general'); await count(p,act('create'),0);
  await click(p,'detail','5'); await count(p,act('upload'),0);
  await p.keyboard.press('Escape'); await click(p,'reset-archive');
  await click(p,'create'); await click(p,'create-sample'); await click(p,'upload');
  await p.selectOption('#sample-format','DOCX'); await click(p,'queue-sample');
  await contains(p,'.job.expanded','DOCX'); await contains(p,'.job.expanded','等待解析合成样例');
  await open(p,'tasks');
  await click(p,'job-status','failed'); await count(p,'.job',1);
  await click(p,'job-toggle','7-2'); await contains(p,'.attempt','连接超时');
  await click(p,'retry'); await click(p,'retry-confirm');
  await contains(p,'.job.expanded','第 2 次处理');
  await click(p,'ocr');
  assert.ok(await p.isDisabled(act('ocr-done')));
  await p.fill('#ocr-text','30 个自然日'); await p.check('#verified'); await click(p,'ocr-done');
  await click(p,'job-status','queued'); await count(p,'.job',2);
  await click(p,'page','admin');
  await click(p,'admin-tab','授权记录'); await contains(p,'.list','只读 → 编辑');
  await click(p,'account'); await contains(p,'#layer','演示账号');
  console.log('Archives, versions, tasks, account and audit OK');
}
async function mobileTests(p) {
  await p.setViewportSize({width:390,height:844});
  await open(p,'home');
  await p.click('#bar '+act('nav')); await click(p,'page','archive');
  await p.check('#all-mobile'); await count(p,'tr.picked',7);
  await checkSize(p,'mobile checked');
  await click(p,'unpick');
  await click(p,'detail','1'); await click(p,'detail-tab','版本记录');
  await click(p,'ask-one','1-2'); await contains(p,'.scope-button','V2');
  await p.fill('#question','付款期限'); await p.press('#question','Enter');
  await p.click('.citation');
  await contains(p,'dialog .paper mark','45 个自然日');
  await click(p,'expand-source'); await count(p,'dialog[open]',2);
  await p.keyboard.press('Escape'); await p.keyboard.press('Escape');
  await count(p,'dialog[open]',0);
  await p.click('#bar '+act('nav')); await p.keyboard.press('Escape');
  await count(p,'.show-nav',0);
  await p.setViewportSize({width:320,height:640}); await open(p,'home');
  await click(p,'filters'); await checkSize(p,'mobile filter'); await p.keyboard.press('Escape');
  await click(p,'consent'); await p.check('#plan'); await p.check('#summary'); await click(p,'set-consent');
  await checkSize(p,'mobile consent');
  await p.setViewportSize({width:1440,height:900});
  await p.goto(pathToFileURL(join(__dirname,'mobile.html')).href);
  const frame=p.frameLocator('iframe');
  await frame.locator('.example-link').click();
  await frame.locator('.citation').first().click();
  await frame.locator('dialog .paper mark').waitFor();
  console.log('Mobile navigation, controls, evidence, preview frame OK');
}
async function capture(p) {
  for (const [device,width,height] of [['desktop',1440,900],['mobile',390,844]]) {
    await p.setViewportSize({width,height});
    for (const route of ['home','consent','result','archive','detail','versions','tasks']) {
      await open(p,['detail','versions'].includes(route)?'archive':route==='consent'?'home':route);
      if (route==='detail'||route==='versions') await click(p,'detail','1');
      if (route==='versions') await click(p,'diff');
      if (route==='consent') await click(p,'consent');
      await p.mouse.move(0,0);
      await p.evaluate(()=>document.fonts.ready);
      await p.screenshot({path:join(__dirname,'shots',device+'-'+route+'.png'),animations:'disabled'});
      if (device==='mobile' && route==='result') {
        await p.locator('.citation').first().click();
        await p.screenshot({path:join(__dirname,'shots','mobile-evidence.png'),animations:'disabled'});
      }
    }
  }
  console.log('Captured 15 browser views');
}
async function gallery(p) {
  const review = pathToFileURL(join(__dirname,'review.html')).href;
  const names=['home','consent','result','evidence','archive','detail','versions','tasks'];
  const selectors=['#question','#plan','.matrix','.evidence-head','.archive-table','#layer.detail','#overlay[open] .diff','.jobs'];
  await p.setViewportSize({width:1440,height:900});
  await p.goto(review);
  for (const [i,name] of names.entries()) {
    await p.click('[data-page="'+name+'"]');
    await p.waitForFunction(key=>document.querySelector('[data-page="'+key+'"]').getAttribute('aria-pressed')==='true',name);
    await p.locator('figure img').evaluateAll(nodes=>Promise.all(nodes.map(img=>img.decode())));
    assert.deepEqual(await p.locator('figure img').evaluateAll(ns=>ns.map(n=>[n.naturalWidth,n.naturalHeight])),[[1440,900],[390,844]]);
    const href=await p.locator('#open').getAttribute('href');
    const phone=await p.locator('#phone').getAttribute('href');
    const demo=await p.context().newPage();
    try {
      demo.setDefaultTimeout(3500);
      demo.on('pageerror',err=>errors.push(err.message));
      await demo.route(/^https?:/,route=>{errors.push('Network request from gallery');return route.abort();});
      await demo.goto(new URL(href,review).href);
      await demo.waitForSelector(selectors[i]);
      await demo.goto(new URL(phone,review).href);
      await demo.frameLocator('iframe').locator(selectors[i]).first().waitFor();
    } finally { await demo.close(); }
  }
  for (const device of ['desktop','mobile','both']) {
    await p.click('[data-device="'+device+'"]');
    await count(p,'figure img',device==='both'?2:1);
  }
  console.log('Review screenshots, dimensions and 16 interactive links OK');
}
async function main() {
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,
    args:['--disable-background-networking']});
  try {
    console.log('Chromium engine',browser.version());
    const context=await browser.newContext({viewport:{width:1440,height:900},reducedMotion:'reduce'});
    const p=await context.newPage();
    p.setDefaultTimeout(4000);
    p.on('pageerror',err=>errors.push(err.message));
    p.on('console',msg=>{if (msg.type()==='error') errors.push(msg.text());});
    await p.route(/^https?:/,route=>{errors.push('Unexpected network request');return route.abort();});
    if (!process.argv.includes('--quick')) await layouts(p);
    assert.deepEqual(errors,[]);
    await p.setViewportSize({width:1440,height:900});
    await analysisTests(p);
    await recordTests(p);
    await mobileTests(p);
    assert.deepEqual(errors,[]);
    if (process.argv.includes('--capture')) await capture(p);
    if (!process.argv.includes('--quick')) await gallery(p);
    assert.deepEqual(errors,[]);
    console.log('No external requests, console errors or uncaught exceptions');
  } finally { await browser.close(); }
}
main().catch(err=>{ console.error(err); process.exitCode=1; });
