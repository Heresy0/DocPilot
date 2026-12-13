// Static layout regression. No login, application server, or network required.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');

const ui = path.resolve(__dirname, '../backend/app/contracts/static');
const widths = [320, 360, 375, 390, 399, 414, 430, 510, 640, 768, 905, 1024, 1280, 1350, 1540];

async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_BIN, headless: true, args: ['--disable-background-networking'],
  });
  try {
    const page = await browser.newPage();
    await page.route('**/*', route => route.abort());
    const markup = fs.readFileSync(path.join(ui, 'index.html'), 'utf8')
      .replace(/<link [^>]+>|<script [^>]+><\/script>/g, '');
    await page.setContent(markup);
    await page.addStyleTag({path: path.join(ui, 'workspace.css')});
    await page.evaluate(() => {
      for (const id of ['workspace-tabs', 'archive-panel', 'logout', 'account-name', 'new-contract']) {
        document.getElementById(id).hidden = false;
      }
      document.getElementById('sign-in').hidden = true;
      document.getElementById('account-name').textContent = '档案部门演示管理员';
      document.getElementById('archive-count').textContent = '共有 29 份合同，已授权的档案';
      document.getElementById('page-range').textContent = '第 1–20 份，共 29 份';
      document.getElementById('contract-rows').innerHTML = [
        '<tr><td class="select-cell"><input type="checkbox" aria-label="选择"></td>',
        '<td><button class="button-link">合成合同</button><span class="cell-meta">C-123 · 采购</span></td>',
        '<td>样本甲方有限公司 / 样本乙方有限公司</td><td class="nowrap">CNY 123,456.00</td>',
        '<td class="nowrap">2030-12-01</td><td>V1</td><td><button class="button">查看</button></td></tr>',
      ].join('');
    });
    for (const width of widths) {
      await page.setViewportSize({width, height: 844});
      const sizes = await page.evaluate(() => {
        const controls = document.querySelectorAll('#archive-filters label, #archive-filters .form-actions');
        const row = document.querySelector('#contract-rows tr');
        const scroller = document.querySelector('.table-scroll');
        return {
          shell: document.documentElement.scrollWidth,
          overflow: Array.from(controls).filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.textContent),
          tableOverflow: scroller.scrollWidth - scroller.clientWidth,
          visible: Array.from(row.cells).every(cell => cell.getBoundingClientRect().height > 0),
        };
      });
      assert.ok(sizes.shell <= width + 1, 'Page overflows at ' + width);
      assert.deepEqual(sizes.overflow, [], 'Filters overflow at ' + width);
      assert.ok(sizes.visible, 'Some cells are hidden at ' + width);
      if (width <= 640) assert.ok(sizes.tableOverflow <= 1, 'Mobile table overflows at ' + width);
    }
    console.log('Verified ' + widths.length + ' archive viewport widths.');
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
