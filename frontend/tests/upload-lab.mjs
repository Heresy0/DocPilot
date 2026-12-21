// Opt-in live smoke. Only access the synthetic lab's two loopback ports.
import { chromium } from 'playwright-core';
import { readFileSync, writeFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const root = 'http://127.0.0.1:31842';
const file = new URL('../../backend/tests/fixtures/pdfs/structured_policy.pdf', import.meta.url);
const {users} = JSON.parse(readFileSync(new URL('../../tmp/go-reg-lab/realm.json',import.meta.url)));
const library = process.env.LAB_UPLOAD_LIBRARY_ID;
if (library) assert.match(library, /^[a-f0-9-]{36}$/);
const legacy = process.argv.includes('--legacy');
const batch = process.argv.includes('--batch');
const resume = process.argv.includes('--resume');
const refresh = process.argv.includes('--refresh');
const controls = process.argv.includes('--controls');
assert.ok(!controls || (batch && !resume));
assert.ok(!refresh || (resume && !batch && !legacy));
const partCalls = [];
let stopped, release;
const onSecond = new Promise(resolve=>{stopped=resolve;});
const waiting = new Promise(resolve=>{release=resolve;});
const repair = process.argv.includes('--repair');
const drop = process.argv.includes('--lost');
assert.ok(!legacy || !(batch || repair || drop));
assert.ok(!repair || batch);
assert.equal(users[0].username, 'writer');
const browser = await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN,
  args:['--disable-background-networking']});
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(22000);
  const statuses = {};
  const errors = [];
  page.on('response', r => {
    const url = new URL(r.url());
    if (url.origin === root && url.pathname.startsWith('/api/')) {
      statuses[r.status()] = (statuses[r.status()] ?? 0) + 1;
    }
  });
  page.on('pageerror', e => errors.push(e.name));
  const selectLibrary = async name => {
    if (!library) return;
    const field = page.locator('dialog [name='+name+']');
    await field.selectOption(library);
    assert.equal(await field.inputValue(), library);
  };
  let reservations = 0;
  let legacyUploads = 0;
  let lostReceipt;
  let loginDelay;
  let lost = false;
  let submits = 0;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (![root,'http://127.0.0.1:31843'].includes(url.origin)) return route.abort();
    if (url.origin===root && url.pathname.startsWith('/api/')) {
      // The sandbox's Java and WSL clocks can drift by several seconds.
      // Delay the first API requests after login. Keep both verifiers strict.
      if (route.request().headers().authorization) {
        loginDelay ??= new Promise(resolve=>setTimeout(resolve,6000));
        await loginDelay;
      }
    }
    if (route.request().method() === 'POST') {
      if (url.pathname === '/api/uploads') reservations++;
      if (url.pathname.endsWith('/versions')) legacyUploads++;
    }
    if ((resume || controls) && route.request().method()==='PUT' && url.pathname.includes('/parts/')) {
      const n=Number(url.pathname.split('/').pop());
      partCalls.push(n);
      if (n===2 && partCalls.length===2) {
        stopped();
        await waiting;
        return route.abort('aborted').catch(()=>{});
      }
    }
    if (url.pathname.endsWith('/dispatch')) {
      submits++;
      if (drop && !lost) {
        const committed = await route.fetch();
        assert.equal(committed.status(),202);
        const decision=await committed.json();
        lostReceipt=batch?decision.items[0]:decision;
        assert.equal(lostReceipt.registration,'queued');
        assert.ok(lostReceipt.upload_id && !lostReceipt.receipt);
        lost = true;
        return route.abort('failed');
      }
    }
    return route.continue();
  });
  const click = name => page.getByRole('button',{name,exact:true}).last().click();
  await page.goto(root);
  await click('企业账号登录');
  await page.locator('#username').fill(users[0].username);
  await page.locator('#password').fill(users[0].credentials[0].value);
  await page.locator('#kc-login').click();
  await click('合同档案');
  if (batch) {
    await click('批量导入');
    await selectLibrary('library');
    const number = 'LAB-'+Date.now();
    const csv = 'row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on\n' +
      'R1,create,browser.pdf,'+number+',浏览器批量,service,,,,,,,,';
    await page.locator('dialog [name=manifest]').setInputFiles({name:'sample.csv', mimeType:'text/csv',buffer:Buffer.from(csv)});
    await page.locator('dialog [name=originals]').setInputFiles({name:'browser.pdf',mimeType:'application/pdf',buffer:controls ? Buffer.concat([readFileSync(file),Buffer.alloc(5*1024*1024,32)]) : readFileSync(file)});
    await click('预检清单');
    await click('确认导入 1 项');
    if (controls) {
      await Promise.race([onSecond,page.waitForTimeout(25000).then(()=>{throw Error('missing batch part 2');})]);
      await click('暂停批次');
      release();
      await click('恢复批次');
      await click('继续 1 项');
    }
    await page.getByText(/已登记 1 · 可检索 1/).waitFor({timeout:30000});
    await page.getByText(/传输 已暂存 · 登记 已受理 · 文档 可检索/).waitFor();
    await click('关闭');
    await click('批量导入');
    await selectLibrary('library');
    const append = csv.split('\n')[0] + '\n' +
      ['R2','append','second.pdf',...Array(11).fill('')].join(',');
    await page.locator('dialog [name=manifest]').setInputFiles({name:'append.csv',mimeType:'text/csv',buffer:Buffer.from(append)});
    await page.locator('dialog [name=originals]').setInputFiles({name:'second.pdf',mimeType:'application/pdf',
      buffer:Buffer.concat([readFileSync(file),Buffer.from('\n%browser-2')])});
    await page.getByText('CSV 列名与追加规则').click();
    await click('查询追加目标');
    await page.locator('dialog [name=row]').fill('R2');
    await page.locator('dialog [name=number]').fill(number);
    await click('查询');
    await click('回填 R2');
    await click('预检清单');
    await page.getByText(/追加至 .*最新 V1/).waitFor();
    await click('确认导入 1 项');
    await page.getByText(/已登记 1 · 可检索 1/).waitFor({timeout:30000});
    await page.getByText('V2 · 当前',{exact:true}).waitFor();
    await click('关闭');
    await click('批量导入');
    await selectLibrary('library');
    await click('找回批次');
    await page.getByRole('button',{name:/已确认/}).first().click();
    await page.getByText('V2 · 当前',{exact:true}).waitFor();
    assert.equal(submits,2);
    if (controls) assert.deepEqual(partCalls,[1,2,2]);
    if (drop) assert.equal(lost,true);
    console.log('Browser batch ready, append target, history and version checked');
    if (repair) {
      await click('关闭');
      await click('批量导入');
      await selectLibrary('library');
      const rejected = csv.replace('R1,create,browser.pdf,', 'R3,create,repair.pdf,')
        .replace(number, number+'-repair');
      await page.locator('dialog [name=manifest]').setInputFiles({
        name:'repair.csv', mimeType:'text/csv', buffer:Buffer.from(rejected),
      });
      await page.locator('dialog [name=originals]').setInputFiles({
        name:'repair.pdf', mimeType:'application/pdf', buffer:Buffer.from('bad header'),
      });
      await click('预检清单');
      await click('确认导入 1 项');
      await page.getByText('传输 失败 · 登记 待提交 · 文档 未开始').waitFor();
      await page.getByText('文件内容不符，请选择同名修正件').waitFor();
      const downloaded=page.waitForEvent('download');
      await click('导出失败清单');
      const download=await downloaded;
      const report=readFileSync(await download.path(),'utf8').trim().split(/\r?\n/);
      assert.equal(report.length,2);
      assert.equal(report[0],'row_key,filename,code,action');
      assert.ok(report[1].startsWith('R3,repair.pdf,invalid_content,'));
      await click('重试');
      await page.locator('dialog [name=file]').setInputFiles({
        name:'repair.pdf', mimeType:'application/pdf', buffer:readFileSync(file),
      });
      const response = page.waitForResponse(r=>r.request().method()==='POST' &&
        r.url().endsWith('/items/R3/retry'));
      await click('确认修订并上传');
      assert.equal((await (await response).json()).revision,2);
      await page.getByText(/已登记 1 · 可检索 1/).waitFor({timeout:30000});
      await page.getByText('V1 · 当前',{exact:true}).waitFor();
      assert.equal(submits,3);
      console.log('Browser rejected transfer corrected by a new revision only');
    }
  } else {
    await click('新建合同');
    await selectLibrary('library_id');
    const uiNumber='UI-' + Date.now();
    await page.locator('dialog [name=number]').fill(uiNumber);
    await page.locator('dialog [name=title]').fill('浏览器合成档案');
    await click('创建并继续');
    if (!legacy) {
      await page.locator('dialog [name=delegate]').check();
      await page.locator('dialog [name=file]').setInputFiles({name:'invalid.pdf', mimeType:'application/pdf', buffer:Buffer.from('wrong header')});
      await click('上传并处理');
      await page.getByText(/文件内容与扩展名不符/).waitFor();
      assert.equal(submits,0);
      assert.equal(reservations,0);
    }
    const body=readFileSync(file);
    const selected={name:'test.pdf', mimeType:'application/pdf',buffer:resume ? Buffer.concat([body,Buffer.alloc(5*1024*1024,32)]) : body};
    await page.locator('dialog [name=file]').setInputFiles(selected);
    if (resume) {
      await click('上传并处理');
      await Promise.race([onSecond,page.waitForTimeout(25000).then(()=>{throw Error('missing part 2');})]);
      await click('暂停上传');
      release();
      await page.getByText(/已暂停。请点击/).waitFor();
      if (refresh) {
        loginDelay=undefined;
        await page.reload();
        await click('企业账号登录');
        await click('合同档案');
        await page.getByRole('searchbox',{name:'合同编号'}).fill(uiNumber);
        const found=page.waitForResponse(r=>r.url().includes(uiNumber));
        await click('查询编号');
        assert.equal((await found).status(),200);
        await click('打开浏览器合成档案');
      } else {
        await click('取消');
      }
      await click('上传版本');
      await page.locator('dialog [name=delegate]').check();
      const wrong=Buffer.from(selected.buffer);
      wrong[wrong.length-1]=99;
      await page.locator('dialog [name=file]').setInputFiles({...selected,buffer:wrong});
      await click('核对上次上传');
      await page.getByText(/原件内容与上次选择不符/).waitFor();
      assert.deepEqual(partCalls,[1,2]);
      assert.equal(await page.locator('.upload-progress').innerText(),'');
      await page.locator('dialog [name=file]').setInputFiles(selected);
    }
    const response=drop ? undefined : page.waitForResponse(r => r.request().method()==='POST' &&
        r.url().endsWith(legacy ? '/versions':'/dispatch'));
    await click(resume ? '核对上次上传' : '上传并处理');
    if (response) assert.equal((await response).status(),202);
    else {
      await page.getByText(/待核对，可重新打开/).waitFor();
      assert.equal(lost,true);
      await click('取消');
      await click('上传版本');
      const check = page.waitForResponse(r=>r.request().method()==='GET' &&
        /^\/api\/uploads\/[a-f0-9-]+$/.test(new URL(r.url()).pathname));
      await click('核对上次上传');
      const recovered = await (await check).json();
      assert.equal(recovered.id,lostReceipt.upload_id);
      assert.ok(['queued','submitting','retry','accepted'].includes(recovered.registration));
      assert.equal(submits,1);
    }
    await page.getByRole('dialog',{name:'上传版本'}).waitFor({state:'hidden'});
    assert.equal(await page.evaluate(() => Object.keys(sessionStorage)
      .filter(key=>key.startsWith('docpilot-upload-')).length),0);
    if (resume) assert.deepEqual(partCalls,[1,2,2]);
    console.log('Browser upload accepted');
  }
  assert.deepEqual(errors, []);
  assert.equal(lost,drop);
  assert.equal(reservations,legacy || batch ? 0 : 1);
  assert.equal(submits,legacy ? 0 : batch ? (repair ? 3 : 2) : 1);
  assert.equal(legacyUploads,legacy ? 1 : 0);
  const dest = 'browser-'+Date.now()+'.json';
  writeFileSync(new URL('../../tmp/go-reg-lab/'+dest,import.meta.url),
    JSON.stringify({library,legacy,batch,resume,refresh,controls,partCalls,repair,lost,reservations,submits,legacyUploads,statuses,errors}),
    {flag:'wx'});
  console.log(dest);
} finally { await browser.close(); }
