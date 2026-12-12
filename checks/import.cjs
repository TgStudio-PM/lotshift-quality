'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdtemp, rm } = require('node:fs/promises');
const { once } = require('node:events');
const os = require('node:os');
const path = require('node:path');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright-core');

async function verify() {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'lotshift-import-'));
  const server = spawn('python', ['-u', 'app.py', '--port', '0', '--db', path.join(dir, 'station.sqlite3')], {
    cwd: path.resolve(__dirname, '..'), windowsHide: true, stdio: ['ignore', 'pipe', 'inherit'],
  });
  const stopped = once(server, 'exit');
  const lines = createInterface({input: server.stdout});
  let browser;
  try {
    const ready = await Promise.race([
      once(lines, 'line').then(([line]) => line),
      stopped.then(([code]) => { throw Error('Station exited before startup: ' + code); }),
    ]);
    const url = ready.match(/http:\/\/127\.0\.0\.1:\d+/)[0];
    browser = await chromium.launch();
    const page = await browser.newPage();
    await page.goto(url);
    await page.getByRole('button', {name: '导入抽检', exact: true}).click();
    const prefix = 'record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on\nQC-1,';
    // GBK bytes for 包装线. The rest of the fixture uses ASCII shared by both encodings.
    const bytes = Buffer.concat([Buffer.from(prefix), Buffer.from('b0fcd7b0cfdf', 'hex'),
      Buffer.from(',B-1,A,Li,10,1,label,2026-12-10\n')]);
    await page.locator('#file').setInputFiles({name: 'shift.csv', mimeType: 'text/csv', buffer: bytes});
    await page.getByText(/文件与所选编码不匹配/).waitFor();
    assert.ok(await page.locator('#confirmImport').isDisabled());
    assert.deepEqual(await (await page.request.get(url+'/api/records')).json(), []);
    await page.getByLabel('文件编码').selectOption('gb18030');
    await page.locator('#excerpt').getByText(/QC-1,包装线,B-1/).waitFor();
    await page.getByRole('button',{name:'确认导入'}).click();
    await page.locator('.record').filter({hasText:'包装线'}).waitFor();
    const rows = await (await page.request.get(url+'/api/records')).json();
    assert.equal(rows.length, 1);
    assert.equal(rows[0].line, '包装线');
    await page.getByRole('button', {name:'导入抽检',exact:true}).click();
    await page.locator('#file').setInputFiles({name:'utf8.csv',mimeType:'text/csv',
      buffer:Buffer.from('\uFEFF'+prefix+'包装线,B-1,A,Li,10,1,label,2026-12-10\n')});
    await page.getByText('新增 0 条 · 异常 0 条 · 已有 1 条').waitFor();
    assert.ok(await page.locator('#confirmImport').isDisabled());
    console.log('CSV rejected on encoding mismatch, imported as GB18030 and deduplicated on UTF-8 reimport.');
  } finally {
    lines.close();
    try { if (browser) await browser.close(); }
    finally {
      server.kill();
      await stopped;
      await rm(dir, {recursive:true,force:true,maxRetries:3});
    }
  }
}
verify().catch(error => { console.error(error); process.exitCode = 1; });
