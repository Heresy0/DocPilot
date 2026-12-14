import './styles/workspace.css';
import './styles/application.css';
import { loadConfig, message } from './api/client.ts';
import { AuthSession } from './auth/session.ts';
import { brand, button, loading } from './components/controls.ts';
import { find, html, render, type Content } from './components/html.ts';
import { icon } from './components/icons.ts';
import { Workspace, type Routes } from './layouts/workspace.ts';

import { tasks } from './pages/tasks.ts';
import { admin } from './pages/admin.ts';
import { historyPage } from './pages/history.ts';
import { analysis } from './pages/analysis/index.ts';
import { archive } from './pages/archive/list.ts';

const root = find(document, '#root');
const routes: Routes = { home: analysis, archive, tasks, admin, history: historyPage };

function gate(body: Content, error = '') {
  document.title = 'DocPilot · 企业登录';
  render(root, html`<main id="main" tabindex="-1" class="gate"><div>
    <div class="brand">${brand}DocPilot</div><h1>合同档案与智能检索</h1>
    ${error && html`<p role="alert" class="form-error">${error}</p>`}
    ${body}</div></main>`);
}

async function boot() {
  gate(loading('正在读取登录配置…'));
  try {
    const config = await loadConfig();
    const auth = new AuthSession(config);
    function login(error = '') {
      gate(button(html`企业账号登录 ${icon('arrow')}`, async () => {
        gate(loading('正在打开企业登录…'));
        try { await auth.login(); }
        catch { login('无法发起登录，请使用安全连接并允许临时会话存储。'); }
      }, 'button primary'), error);
    }
    try {
      if (await auth.callback()) new Workspace(root, config, auth, routes, login);
      else login();
    } catch {
      login('登录未完成或校验已过期，请重新登录。');
    }
  } catch (error) {
    gate(button('重新加载配置', () => void boot()), message(error));
  }
}
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
void boot();
