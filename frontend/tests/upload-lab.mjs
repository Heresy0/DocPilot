// Opt-in live smoke. Only access the synthetic lab's two loopback ports.
import { chromium } from 'playwright-core';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const root = 'http://127.0.0.1:29842';
const file = new URL('../../backend/tests/fixtures/pdfs/structured_policy.pdf', import.meta.url);
const {users} = JSON.parse(readFileSync(new URL('../../tmp/go-reg-lab/realm.json',import.meta.url)));
const browser = await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN,
  args:['--disable-background-networking']});
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(22000);
  page.on('response', r=>{if (r.status()>=400) console.log(r.status(),new URL(r.url()).pathname);});
  page.on('pageerror',e=>console.log('page error',e.name));
  let loginDelay;
  let lost = false;
  let submits = 0;
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (![root,'http://127.0.0.1:29843'].includes(url.origin)) return route.abort();
    if (url.origin===root && url.pathname.startsWith('/api/')) {
      // The sandbox's Java and WSL clocks can drift by several seconds.
      // Delay the first API requests after login. Keep both verifiers strict.
      if (route.request().headers().authorization) {
        loginDelay ??= new Promise(resolve=>setTimeout(resolve,6000));
        await loginDelay;
      }
    }
    if (url.pathname.endsWith('/submit')) {
      submits++;
      if (process.argv.includes('--lost') && !lost) {
        const committed = await route.fetch();
        assert.equal(committed.status(),202);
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
  if (process.argv.includes('--batch')) {
    await click('批量导入');
    const number = 'LAB-'+Date.now();
    const csv = 'row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on\n' +
      'R1,create,browser.pdf,'+number+',浏览器批量,service,,,,,,,,';
    await page.locator('dialog [name=manifest]').setInputFiles({name:'sample.csv', mimeType:'text/csv',buffer:Buffer.from(csv)});
    await page.locator('dialog [name=originals]').setInputFiles({name:'browser.pdf',mimeType:'application/pdf',buffer:readFileSync(file)});
    await click('预检清单');
    await click('确认导入 1 项');
    await page.getByText(/已登记 1 · 可检索 1/).waitFor({timeout:30000});
    await page.getByText(/传输 已暂存 · 登记 已受理 · 文档 可检索/).waitFor();
    await click('关闭');
    await click('批量导入');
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
    await click('找回批次');
    await page.getByRole('button',{name:/已确认/}).first().click();
    await page.getByText('V2 · 当前',{exact:true}).waitFor();
    assert.equal(submits,2);
    if (process.argv.includes('--lost')) assert.equal(lost,true);
    console.log('Browser batch ready, append target, history and version checked');
    if (process.argv.includes('--repair')) {
      await click('关闭');
      await click('批量导入');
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
  await page.locator('dialog [name=number]').fill('UI-' + Date.now());
  await page.locator('dialog [name=title]').fill('浏览器合成档案');
  await click('创建并继续');
  if (!process.argv.includes('--legacy')) {
    await page.locator('dialog [name=file]').setInputFiles({name:'invalid.pdf', mimeType:'application/pdf', buffer:Buffer.from('wrong header')});
    await click('上传并处理');
    await page.getByText(/文件内容与扩展名不符/).waitFor();
    assert.equal(submits,0);
  }
  await page.locator('dialog [name=file]').setInputFiles({name:'test.pdf', mimeType:'application/pdf',buffer:readFileSync(file)});
  const response=process.argv.includes('--lost') ? undefined : page.waitForResponse(r => r.request().method()==='POST' &&
      r.url().endsWith(process.argv.includes('--legacy') ? '/versions':'/submit'));
  await click('上传并处理');
  if (response) assert.equal((await response).status(),202);
  else {
    await page.getByText(/待核对，可重新打开/).waitFor();
    assert.equal(lost,true);
    await click('取消');
    await click('上传版本');
    await click('核对上次上传');
    assert.equal(submits,1);
  }
  await page.getByRole('dialog',{name:'上传版本'}).waitFor({state:'hidden'});
  console.log('Browser upload accepted');
  }
} finally { await browser.close(); }
