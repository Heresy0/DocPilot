import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Client, parseConfig, query } from '../src/api/client.ts';
import { html } from '../src/components/html.ts';

const config = { issuer:'http://127.0.0.1:28182/realms/isolated', client_id:'test', base_path:'', max_upload_bytes:1000 };
const create = (expired = () => {}) => new Client(
  { token:async () => 'fake', accessToken:'fake', config, clear() {} }, new AbortController().signal, expired);
const signal = new AbortController().signal;
test('runtime config refuses unsafe origins, bad prefixes and invalid upload limits', () => {
  assert.equal(parseConfig(config).analysis_provider, null);
  for (const change of [{ issuer:'javascript:void(0)' }, { issuer:'http://user:secret@example.com' },
    { base_path:'//example.com' }, { base_path:'/../' }, { max_upload_bytes:-1 }, { client_id:'' }]) {
    assert.throws(() => parseConfig({...config, ...change}));
  }
});
test('no authorization headers outside the API and no implicit retries', async () => {
  let attempts = 0;
  global.fetch = async (url, init) => {
    attempts++;
    assert.equal(init.headers.get('Authorization'), 'Bearer fake');
    assert.equal(init.cache, 'no-store');
    assert.equal(init.redirect, 'error');
    return Response.json({detail:'internal'}, {status:503});
  };
  for (const path of ['//example.org','/api/../','/api/a#hash','http://example.org/api/a']) {
    await assert.rejects(create().get(path,signal), /路径/);
  }
  assert.equal(attempts, 0);
  await assert.rejects(create().write('/api/contracts',signal,{title:'sample'}), /503/);
  assert.equal(attempts, 1);
});
test('401 terminates current session and 404 conceals existence', async () => {
  let out = 0;
  const client = create(() => out++);
  global.fetch = async () => Response.json({}, {status:401});
  await assert.rejects(client.get('/api/contracts', signal), /过期/);
  assert.equal(out, 1);
  global.fetch = async () => Response.json({detail:'secret'}, {status:404});
  await assert.rejects(create().get('/api/contracts',signal), /内容不可用/);
});
test('late success is ignored after view change and 204 needs no JSON', async () => {
  const c = new AbortController();
  global.fetch = async () => { c.abort(); return Response.json([]); };
  await assert.rejects(create().get('/api/contracts', c.signal), { name:'AbortError' });
  global.fetch = async () => new Response(null, {status:204});
  assert.equal(await create().write('/api/contracts/links/abc',signal,undefined,'DELETE'), undefined);
});
test('query parameters preserve zero, template text and attributes are escaped', () => {
  assert.equal(query({k:'', z:0, x:'&'}),'?z=0&x=%26');
  assert.equal(html`<b title="${'" onerror="f'}">${['<svg>',html`<i>${'&'}</i>`]}</b>`.value,
    '<b title="&quot; onerror=&quot;f">&lt;svg&gt;<i>&amp;</i></b>');
});
