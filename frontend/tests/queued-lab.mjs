// This browser can only reach the private 5A/5B fixture and its test realm.
import {chromium} from 'playwright-core';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';

const [step,library,number]=process.argv.slice(2);
assert.match(library,/^[a-f0-9-]{36}$/);
assert.match(number,/^CLOSE-[0-9]+$/);
const root='http://127.0.0.1:31842';
const fixture=new URL('../../tmp/go-reg-lab/realm.json',import.meta.url);
const user=JSON.parse(readFileSync(fixture)).users.find(x=>x.username==='writer');
const upload={name:'close.pdf',mimeType:'application/pdf',buffer:readFileSync(
  new URL('../../backend/tests/fixtures/pdfs/structured_policy.pdf',import.meta.url))};
const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN,
  args:['--disable-background-networking']});
try {
  const page=await browser.newPage();
  const errors=[];
  const seen=[];
  let first;
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if (![root,'http://127.0.0.1:31843'].includes(u.origin)) return route.abort();
    if (u.pathname.startsWith('/api/') && route.request().headers().authorization){
      first??=new Promise(resolve=>setTimeout(resolve,5200));
      await first;
    }
    if (u.pathname.endsWith('/dispatch') || u.pathname.endsWith('/submit')) seen.push(u.pathname);
    return route.continue();
  });
  const click=name=>page.getByRole('button',{name,exact:true}).last().click();
  const field=name=>page.locator('dialog [name='+name+']').last();
  const dispatch=()=>page.waitForResponse(r=>r.url().endsWith('/dispatch'));
  const queued=async response=>{
    const r=await response;
    assert.equal(r.status(),202);
    const b=await r.json();
    const item=b.items?b.items[0]:b;
    assert.equal(item.registration,'queued');
    assert.equal(item.status_url,'/api/uploads/'+item.upload_id);
    assert.ok(!item.receipt);
    return item.upload_id;
  };
  await page.goto(root);
  await click('企业账号登录');
  await page.locator('#username').fill(user.username);
  await page.locator('#password').fill(user.credentials[0].value);
  await page.locator('#kc-login').click();
  await click('合同档案');
  if (step==='send'){
    await click('新建合同');
    await field('library_id').selectOption(library);
    await field('number').fill(number);
    await field('title').fill('关页恢复验收');
    await click('创建并继续');
    await field('file').setInputFiles(upload);
    await field('delegate').check();
    const one=dispatch();
    await click('上传并处理');
    const single=await queued(one);
    await page.locator('.upload-progress').filter({hasText:/已排队/}).waitFor();
    await click('取消');
    await page.getByRole('dialog',{name:'合同详情'}).getByRole('button',{name:'关闭',exact:true}).first().click();
    await click('批量导入');
    await field('library').selectOption(library);
    const csv='row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on\n'+
      'R1,create,close.pdf,'+number+'-B,关页批量,service,,,,,,,,';
    await field('manifest').setInputFiles({name:'rows.csv',mimeType:'text/csv',buffer:Buffer.from(csv)});
    await field('originals').setInputFiles(upload);
    await click('预检清单');
    const two=dispatch();
    await click('确认导入 1 项');
    const batch=await queued(two);
    await page.getByText(/登记 已排队 · 文档 未开始/).waitFor();
    assert.equal(seen.length,2);
    console.log(JSON.stringify({single,batch}));
  } else {
    assert.equal(step,'read');
    await page.getByRole('searchbox',{name:'合同编号'}).fill(number);
    const found=page.waitForResponse(r=>r.url().includes(number));
    await click('查询编号');
    assert.equal((await found).status(),200);
    await click('打开关页恢复验收');
    await click('我的上传');
    await page.getByRole('dialog',{name:'我的上传'}).getByText('已受理 V1 · 可检索',{exact:true}).waitFor();
    await page.getByRole('dialog',{name:'我的上传'}).getByRole('button',{name:'关闭',exact:true}).first().click();
    await page.getByRole('dialog',{name:'合同详情'}).getByRole('button',{name:'关闭',exact:true}).first().click();
    await click('批量导入');
    await click('找回批次');
    await page.getByRole('button',{name:/已确认/}).first().click();
    await page.getByText(number+'-B',{exact:false}).first().waitFor();
    await page.getByText(/登记 已受理 · 文档 可检索/).waitFor();
    assert.deepEqual(seen,[]);
    console.log(JSON.stringify({fresh_login:true,accepted:2,ready:2,repeat:0}));
  }
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
