import assert from 'node:assert/strict';
import { library, rows, versions, source, hit } from './fixtures.mjs';

export async function operations(workspace,layout) {
  const created_at = versions[0].created_at;
  const task = {id:'job-0',version_id:'v2',version:2,contract_id:rows[0].id,number:rows[0].number,title:rows[0].title,
    library_id:library.id,created_at,status:'awaiting_review',stage:'awaiting_review',attempts:1,runs:[],retryable:false};
  const failed = {...task,id:'job-1',title:'失败的合成文件',retryable:true,status:'failed',stage:'index',last_error:'合成失败原因'};
  const trace = {id:'trace',mode:'analysis',topics:['payment'],created_at,offset:0,result_count:1,elapsed_ms:50};
  const candidate = {id:'term-1',topic:'payment',period:30,period_unit:'day',source};
  const grant = {id:'test-user',name:'合成同事',permission:'viewer',departments:[{name:'合同部',permission:'editor'}],self:false,effective:'editor'};
  const writes = [];
  let scans = true;
  let pendingChecks = 0;
  let linked = false;
  let conflict = true;
  const {page, click,login} = await workspace({api:async (path,req,reply,route) => {
    const params = new URL(req.url()).searchParams;
    if (req.method() !== 'GET') {
      const body = req.postData() ? req.postDataJSON() : undefined;
      writes.push({path,body,method:req.method()});
      if (path.endsWith('/ocr-review')) scans = false;
      if (path.endsWith('/access')) grant.permission = body.permission;
      if (path.endsWith('/amendments')) linked = true;
      if (req.method() === 'DELETE') { linked = false; await route.fulfill({status:204}); return true; }
      if (path.endsWith('/clauses') && conflict) {
        conflict = false;
        await reply({detail:'复核结论已经变化'},409);
      } else await reply({});
      return true;
    }
    const pageData = items => reply({total:items.length,items,next_offset:null});
    if (path === '/api/contract-tasks') {
      if (scans) await pageData([task,failed]);
      else if (pendingChecks++ === 0) await pageData([{...task,status:'queued',stage:'index'},failed]);
      else await pageData([failed,{...task,status:'succeeded',stage:'ready'}]);
    }
    else if (path === '/api/contract-tasks/job-1') await reply(failed);
    else if (path === '/api/contracts') await pageData(params.get('number')?[rows[1]]:rows.slice(0,3));
    else if (path === '/api/contracts/doc-0') await reply({...rows[0],versions:scans?[{...versions[0],state:'awaiting_review'}]:versions});
    else if (path === '/api/contracts/doc-1') await reply({...rows[1],versions});
    else if (path.endsWith('/ocr-review')) await reply({pages:[{page:3,text:'3O 天',confidence:87},{page:5,text:''}]});
    else if (path.endsWith('/structured')) await reply({
      schema_version:'test',current_values:{party_a:'样本甲方'},fields:{party_a:[{id:'name',value:'样本替换方',source}]},
      clauses:[candidate],clause_reviews:{'term-1':{id:'review-1',action:'confirm',clause:candidate}},
      review_hints:[{id:'currency',kind:'currency',source}],
    });
    else if (path.endsWith('/amendments')) await pageData(linked?[{
      id:'link',editable:true,topic:'payment',scope_note:'分期变更',base:hit,amendment:{...hit,contract_id:'doc-1'},
    }]:[]);
    else if (path.endsWith('/chunks')) await pageData([source]);
    else if (path === '/api/contract-query-traces') await reply({items:[trace],next_before:null});
    else if (path.endsWith('/trace')) await reply({...trace,contracts:[{...hit,results:[{topic:'payment',status:'evidence'}]}]});
    else if (path.endsWith('/trace/review')) await reply({documents:[rows[0]],evidence:[{...hit,labels:[1,'payment']}],steps:[]});
    else if (path.endsWith('/access')) await reply({total:1,items:[grant],visibility:'company',next_offset:null});
    else if (path.endsWith('/access-audit')) await pageData([{...grant,subject_kind:'user',actor:'合成管理员',subject_id:grant.id,previous:'viewer',created_at}]);
    else if (path.endsWith('/contract-audit')) await pageData([{...task,action:'contract.created',actor:'合成管理员'}]);
    else return false;
    return true;
  }});
  await login();
  await click('任务中心');
  await page.locator('.job-line').first().waitFor();
  await layout(page,'tasks');
  await click('复核扫描件');
  const review3 = page.locator('[name=review-3]');
  await review3.check();
  await page.locator('[name=page-3]').fill('30 天');
  assert.equal(await review3.isChecked(),false);
  await review3.check();
  await page.locator('[name=review-5]').check();
  await click('确认并继续索引');
  await page.locator('.job-line .status').filter({hasText:'排队中'}).waitFor();
  await page.locator('.job-line .status').filter({hasText:'已完成'}).waitFor({timeout:7500});
  assert.equal(pendingChecks,2);
  assert.deepEqual(writes.at(-1)?.body,{pages:[{page:3,text:'30 天'},{page:5,text:''}]});
  await page.locator('.job-title').first().click();
  await page.getByText('合成失败原因',{exact:true}).waitFor();
  await click('重试');
  await click('确认重试');
  await page.getByRole('dialog').waitFor({state:'hidden'});
  assert(writes.at(-1).path.endsWith('/job-1/retry'));
  await click('合同档案');
  await page.locator('.archive-link').first().click();
  await click('结构化字段');
  await page.getByText('识别到的条款').waitFor();
  await layout(page,'extraction');
  await page.getByRole('button',{name:'修正',exact:true}).last().click();
  await page.locator('[name=period]').fill('33');
  await click('写入修正值');
  await page.getByText('复核结论已经变化').waitFor();
  assert.equal(writes.at(-1).body.previous_review,'review-1');
  assert.equal(writes.at(-1).body.correction.period,33);
  await click('刷新状态');
  await page.getByRole('button',{name:'修正',exact:true}).first().click();
  await page.locator('[name=value]').fill('重新核验甲方');
  await click('写入修正值');
  await page.getByText('识别到的条款').waitFor();
  assert.deepEqual(writes.at(-1).body,{field:'party_a',action:'correct',candidate_id:'name',value:'重新核验甲方'});
  await click('补充协议');
  await click('关联补充协议');
  await page.locator('[name=base_chunk_id]').selectOption('chunk-1');
  await page.locator('dialog [name=number]').fill(rows[1].number);
  await click('查找档案');
  await page.locator('[name=amendment_chunk_id]').selectOption('chunk-1');
  await page.locator('[name=scope_note]').fill('分期变更');
  await click('确认关联');
  await click('解除关联');
  assert.equal(writes.at(-1).body.amendment_contract_id,rows[1].id);
  await click('确认解除');
  await page.getByText('暂无关联的补充协议。').waitFor();
  assert.equal(writes.at(-1).method,'DELETE');
  await page.keyboard.press('Escape');
  await click('全部分析记录');
  await page.locator('main .row-button').first().click();
  await click('在该页合同中追问');
  await page.getByText('退出追问').waitFor();
  await click('系统管理');
  await page.getByText(/继承自 合同部/).waitFor();
  await layout(page,'access');
  await page.locator('[name=direct]').selectOption('');
  await click('更改');
  await click('确认更改');
  await page.getByText(/继承自 合同部/).waitFor();
  assert.deepEqual(writes.at(-1).body,{subject_kind:'user',subject_id:grant.id,previous:'viewer',permission:null});
  await click('部门授权');
  await page.locator('[name=direct]').selectOption('editor');
  await click('更改');
  await click('确认更改');
  await page.locator('[name=direct]').waitFor();
  assert.equal(writes.at(-1).body.subject_kind,'department');
  await click('权限变更');
  await page.getByText('只读 → 编辑').waitFor();
  await click('操作审计');
  await page.getByText('创建档案').waitFor();
  await page.close();
}
