'use strict';
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { spawn } = require('node:child_process');
const { mkdtemp, rm, readFile } = require('node:fs/promises');
const { once } = require('node:events');
const os = require('node:os');
const { pathToFileURL } = require('node:url');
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
    const context = await browser.newContext({ timezoneId: 'America/New_York' });
    const page = await context.newPage();
    await page.goto(url);
    await page.getByRole('button', {name: '导入抽检', exact: true}).click();
    const templateReady = page.waitForEvent('download');
    await page.getByRole('link', {name: '下载中文空白模板'}).click();
    const template = await templateReady;
    const templateBytes = await readFile(await template.path());
    assert.ok(templateBytes.subarray(0,3).equals(Buffer.from([0xef, 0xbb, 0xbf])));
    const chineseHeader = templateBytes.toString('utf8');
    assert.equal(chineseHeader.trim().split(/\r?\n/).length, 1);
    assert.match(chineseHeader, /首检记录号,产线,批次/);
    const broken = chineseHeader + 'BAD-QTY,包装线,B1,早,Lin,0,1,label,2026-12-20\n' +
      'BAD-DATE,包装线,B1,早,Lin,8,1,label,2026-02-30\n';
    await page.locator('#file').setInputFiles({name:'broken-rows.csv', mimeType:'text/csv', buffer:Buffer.from(broken)});
    await page.getByText('发现 2 处需修正。', {exact:true}).waitFor();
    const invalidRows = page.getByRole('list', {name:'CSV 需要修正的行'});
    await invalidRows.getByText(/第 2 行：抽检数/).waitFor();
    await invalidRows.getByText(/第 3 行：检验日期/).waitFor();
    assert.ok(await page.locator('#confirmImport').isDisabled());
    assert.deepEqual(await (await page.request.get(url+'/api/records')).json(), []);
    const prefix = 'record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on\nQC-1,';
    // GBK bytes for 包装线. The rest of the fixture uses ASCII shared by both encodings.
    const bytes = Buffer.concat([Buffer.from(prefix), Buffer.from('b0fcd7b0cfdf', 'hex'),
      Buffer.from(',B-1,A,Li,10,1,label,2026-12-10\n')]);
    await page.locator('#file').setInputFiles({name: 'shift.csv', mimeType: 'text/csv', buffer: bytes});
    await page.getByText(/文件与所选编码不匹配/).waitFor();
    assert.ok(await invalidRows.isHidden());
    assert.ok(await page.locator('#confirmImport').isDisabled());
    assert.deepEqual(await (await page.request.get(url+'/api/records')).json(), []);
    await page.getByLabel('文件编码').selectOption('gb18030');
    await page.locator('#excerpt').getByText(/QC-1,包装线,B-1/).waitFor();
    const confirmImport = page.getByRole('button',{name:'确认导入'});
    const attempts = [];
    const loseFirstImportResponse = async route => {
      attempts.push(route.request().postData());
      if (attempts.length === 1) {
        const committed = await route.fetch();
        assert.ok(committed.ok());
        await route.abort();
      } else {
        await route.continue();
      }
    };
    await page.route('**/api/import', loseFirstImportResponse);
    await confirmImport.click();
    await page.locator('#preview').getByText(/Failed to fetch/i).waitFor();
    assert.ok(await confirmImport.isEnabled());
    await confirmImport.click();
    await page.locator('.record').filter({hasText:'包装线'}).waitFor();
    assert.equal(attempts.length, 2);
    assert.equal(attempts[0], attempts[1]);
    assert.match(await page.locator('#flash').innerText(), /已有 1 条相同记录/);
    await page.unroute('**/api/import', loseFirstImportResponse);
    const rows = await (await page.request.get(url+'/api/records')).json();
    assert.equal(rows.length, 1);
    assert.equal(rows[0].line, '包装线');
    const detail = page.locator('#detail');
    async function fillRecheck(sampled, defective) {
      await detail.getByLabel('经办人').fill('Lin');
      await detail.getByLabel('处置说明').fill('Line B verification');
      await detail.getByLabel('复检件数').fill(sampled);
      await detail.getByLabel('复检不良数').fill(defective);
    }
    await fillRecheck('10', '0');
    await detail.getByRole('button', {name: '登记复检'}).click();
    await detail.getByRole('button', {name: '确认结单'}).waitFor();
    await fillRecheck('6', '1');
    await detail.getByRole('button', {name: '确认结单'}).click();
    await page.locator('#flash').getByText(/请先登记复检/).waitFor();
    const history = async () => (await page.request.get(url + '/api/events?id=QC-1')).json();
    assert.deepEqual((await history()).map(e => [e.kind, e.sampled, e.defective]), [['recheck', 10, 0]]);
    assert.equal(await detail.getByLabel('复检不良数').inputValue(), '1');
    await detail.getByRole('button', {name: '登记复检'}).click();
    await detail.locator('.badge').filter({hasText: '复检未过'}).waitFor();
    assert.deepEqual((await history()).map(e => [e.kind, e.sampled, e.defective]),
      [['recheck', 10, 0], ['recheck', 6, 1]]);
    const exportText = await (await page.request.get(url + '/handoff.csv')).text();
    const [columns, record] = exportText.trim().split(/\r?\n/).map(line => line.split(','));
    assert.equal(record[columns.indexOf('首检人')], 'Li');
    assert.equal(record[columns.indexOf('最近复检件数')], '6');
    assert.equal(record[columns.indexOf('最近复检不良数')], '1');
    await page.getByLabel('产线', {exact:true}).selectOption('包装线');
    await page.getByText('交班留档', {exact:true}).click();
    await page.getByLabel('交班人', {exact:true}).fill('早班交班人');
    const archiveAttempts = [];
    const loseSavedArchiveResponse = async route => {
      archiveAttempts.push(route.request().postData());
      if (archiveAttempts.length === 1) {
        const saved = await route.fetch();
        assert.equal((await saved.json()).id, 1);
        await route.abort();
      } else {
        await route.continue();
      }
    };
    await page.route('**/api/handoffs', loseSavedArchiveResponse);
    await page.getByRole('button', {name:'保存交班清单'}).click();
    await page.locator('#archiveReceipt').getByText(/暂未收到保存结果/).waitFor({timeout:4000});
    await page.reload();
    await page.getByText('交班留档', {exact:true}).click();
    await page.locator('#archivePendingText').getByText(/包装线 · 早班交班人/).waitFor({timeout:4000});
    await page.getByRole('button', {name:'重试上次留档'}).click();
    const archiveReceipt = page.locator('#archiveReceipt');
    await archiveReceipt.getByText('已保存交班留档 #1，共 1 条未结记录。', {exact:true}).waitFor({timeout:4000});
    assert.ok(await page.locator('#pendingArchive').isHidden());
    await page.unroute('**/api/handoffs', loseSavedArchiveResponse);
    const priorReceipts = await (await page.request.get(url + '/api/handoffs')).json();
    assert.deepEqual(priorReceipts.items.map(item => item.id), [1]);
    assert.equal(archiveAttempts[0], archiveAttempts[1]);
    await page.locator('#archiveItems').getByText(/包装线 · 早班交班人 · 1 条未结记录/).waitFor();
    const openArchivedFile = async (window) => {
      if (await window.locator('#handoffArchive').isHidden()) {
        await window.getByRole('button', {name:'交班留档', exact:true}).click();
      }
      const ready = window.waitForEvent('download');
      await window.getByRole('link', {name:'下载留档 CSV'}).click();
      return readFile(await (await ready).path());
    };
    const archived = await openArchivedFile(page);
    const archiveFilter = page.getByRole('search', {name:'查找交班留档'});
    await archiveFilter.getByLabel('查找留档').fill('未登记交班人');
    await archiveFilter.getByRole('button', {name:'查询留档'}).click();
    await page.getByText('没有符合条件的交班留档。', {exact:true}).waitFor();
    assert.equal(await page.getByRole('link', {name:'下载留档 CSV'}).count(), 0);
    assert.match(await archiveReceipt.innerText(), /已保存交班留档 #1/);
    await archiveFilter.getByLabel('查找留档').fill('#1');
    await archiveFilter.getByRole('button', {name:'查询留档'}).click();
    assert.ok((await openArchivedFile(page)).equals(archived));
    const day = archiveFilter.getByLabel('保存日期');
    await day.fill('2026-03-08');
    const narrowed = page.waitForResponse(response => {
      const request = new URL(response.url());
      return request.pathname === '/api/handoffs' && request.searchParams.has('date_start');
    });
    await archiveFilter.getByRole('button', {name:'查询留档'}).click();
    const dayQuery = new URL((await narrowed).url()).searchParams;
    assert.equal(dayQuery.get('date_start'), '2026-03-08T05:00:00.000Z');
    assert.equal(dayQuery.get('date_end'), '2026-03-09T04:00:00.000Z');
    const savedDay = await page.evaluate(when => {
      const local = new Date(when);
      return [local.getFullYear(), local.getMonth() + 1, local.getDate()]
        .map(value => String(value).padStart(2, '0')).join('-');
    }, priorReceipts.items[0].created);
    await day.fill(savedDay);
    await archiveFilter.getByRole('button', {name:'查询留档'}).click();
    assert.ok((await openArchivedFile(page)).equals(archived));
    assert.equal(archived.toString('utf8').replace(/^\uFEFF/, ''), exportText.replace(/^\uFEFF/, ''));
    await page.getByLabel('产线', {exact:true}).selectOption('');
    await page.getByRole('button', {name:'导入抽检',exact:true}).click();
    await page.locator('#file').setInputFiles({name:'utf8.csv',mimeType:'text/csv',
      buffer:Buffer.from(chineseHeader+'QC-1,包装线,B-1,A,Li,10,1,label,2026-12-10\n')});
    await page.getByText('新增 0 条 · 异常 0 条 · 已有 1 条').waitFor();
    assert.ok(await page.locator('#confirmImport').isDisabled());
    await page.getByRole('button', {name: '关闭'}).click();
    await fillRecheck('12', '2');
    await page.reload();
    await page.getByLabel('记录范围').selectOption('drafts');
    assert.match(await page.locator('#draftRange').textContent(), /（1）/);
    await detail.getByLabel('复检件数').waitFor();
    assert.equal(await detail.getByLabel('复检件数').inputValue(), '12');
    assert.equal(await detail.getByLabel('处置说明').inputValue(), 'Line B verification');
    const otherTab = await page.context().newPage();
    await otherTab.goto(url);
    const otherForm = otherTab.locator('#detail');
    await otherForm.getByLabel('复检件数').waitFor();
    assert.equal(await otherForm.getByLabel('复检件数').inputValue(), '');
    const draftKey = 'lotshift.recheck-drafts.v1';
    const previousScopeDraft = await page.evaluate(key => sessionStorage.getItem(key), draftKey);
    assert.ok(previousScopeDraft);
    await otherTab.evaluate(({key, value}) => sessionStorage.setItem(key, value), {key:draftKey, value:previousScopeDraft});
    await otherTab.route('**/api/draft-session', route => route.fulfill({json:{scope:'another-station-process'}}));
    await otherTab.reload();
    await otherForm.getByLabel('复检件数').waitFor();
    assert.equal(await otherForm.getByLabel('复检件数').inputValue(), '');
    assert.equal(await otherTab.evaluate(key => sessionStorage.getItem(key), draftKey), null);
    await otherTab.close();
    await page.getByLabel('记录范围').selectOption('open');
    await page.getByLabel('搜索批次或单号').fill('no-such-lot');
    await detail.getByText(/选择一条抽检记录/).waitFor();
    await page.getByLabel('搜索批次或单号').fill('QC-1');
    await detail.getByLabel('处置说明').waitFor();
    assert.equal(await detail.getByLabel('复检件数').inputValue(), '12');
    const revision = (await (await page.request.get(url + '/api/records')).json())[0].revision;
    const changed = await page.request.post(url + '/api/action', {data: {
      id: 'QC-1', revision, action: 'recheck', operator: 'Other shift', sampled: 8, defective: 0, note: 'Second shift sample',
    }});
    assert.ok(changed.ok());
    await page.getByLabel('搜索批次或单号').fill('no-such-lot');
    await detail.getByText(/选择一条抽检记录/).waitFor();
    await page.getByLabel('搜索批次或单号').fill('QC-1');
    await detail.getByText(/Second shift sample/).waitFor();
    assert.equal(await detail.locator('.badge').innerText(), '待确认');
    assert.equal(await page.locator('.record .badge').innerText(), '待确认');
    assert.equal(await page.locator('#ready').innerText(), '1');
    assert.ok(await detail.getByRole('button', {name: '登记复检'}).isDisabled());
    assert.equal(await detail.getByLabel('复检不良数').inputValue(), '2');
    await detail.getByRole('button', {name: '已核对最新记录，继续编辑'}).click();
    await detail.getByRole('button', {name: '登记复检'}).click();
    await detail.locator('.badge').filter({hasText: '复检未过'}).waitFor();
    assert.equal(await detail.getByLabel('处置说明').inputValue(), '');
    assert.deepEqual((await history()).slice(-2).map(e => [e.operator, e.sampled, e.defective]),
      [['Other shift', 8, 0], ['Lin', 12, 2]]);
    await fillRecheck('5', '0');
    const sample = await (await page.request.get(url + '/sample.csv')).text();
    assert.ok((await page.request.post(url + '/api/import', {data: {csv: sample}})).ok());
    await page.getByRole('button', {name: '刷新记录'}).click();
    await page.getByLabel('搜索批次或单号').fill('INS-107');
    await detail.getByRole('heading', {name: 'AL-2607'}).waitFor();
    assert.equal(await detail.getByLabel('处置说明').inputValue(), '');
    await page.getByLabel('搜索批次或单号').fill('QC-1');
    await detail.getByRole('heading', {name: 'B-1'}).waitFor();
    assert.equal(await detail.getByLabel('复检件数').inputValue(), '5');
    const latest = (await (await page.request.get(url + '/api/records')).json()).find(r => r.record_id === 'QC-1');
    const decision = {id: 'QC-1', revision: latest.revision, action: 'recheck',
      operator: 'Other shift', sampled: 7, defective: 0, note: 'Accept sample'};
    assert.ok((await page.request.post(url + '/api/action', {data: decision})).ok());
    assert.ok((await page.request.post(url + '/api/action', {data: {...decision, revision: latest.revision + 1,
      sampled: '', defective: '', action: 'close', note: 'Closed by other shift'}})).ok());
    await page.getByLabel('记录范围').selectOption('drafts');
    await detail.getByText(/该记录已结单。下方内容/).waitFor();
    assert.equal(await page.locator('.record .badge').innerText(), '已结单');
    assert.equal(await detail.getByLabel('复检件数').inputValue(), '5');
    assert.ok(!(await detail.getByLabel('复检件数').isEditable()));
    await detail.getByRole('button', {name: '清除此条草稿'}).click();
    await page.getByText('当前标签页暂无复检草稿。', {exact:true}).waitFor();
    assert.equal(await detail.locator('form').count(), 0);
    await page.getByLabel('记录范围').selectOption('all');
    assert.equal(await page.evaluate(key => sessionStorage.getItem(key), draftKey), null);
    const download = page.waitForEvent('download');
    await detail.getByRole('link', {name: '导出批次处置单'}).click();
    const receipt = await download;
    assert.match(receipt.suggestedFilename(), /QC-1.*html$/);
    const saved = path.join(dir, '批次处置单.html');
    await receipt.saveAs(saved);
    const reader = await browser.newContext({offline: true, viewport: {width: 390, height: 844}});
    const document = await reader.newPage();
    await document.goto(pathToFileURL(saved).href);
    await document.getByRole('heading', {name: '批次处置单'}).waitFor();
    assert.deepEqual(await document.locator('tbody tr').evaluateAll(rows =>
      rows.map(row => [...row.cells].slice(1, 5).map(cell => cell.textContent))), [
      ['登记复检', 'Lin', '10', '0'], ['登记复检', 'Lin', '6', '1'],
      ['登记复检', 'Other shift', '8', '0'], ['登记复检', 'Lin', '12', '2'],
      ['登记复检', 'Other shift', '7', '0'], ['确认结单', 'Other shift', '—', '—'],
    ]);
    assert.ok(!(await document.locator('body').innerText()).includes('AL-2607'));
    assert.ok((await openArchivedFile(page)).equals(archived));
    assert.ok(!(await (await page.request.get(url + '/handoff.csv')).text()).includes('QC-1'));
    await document.emulateMedia({media: 'print'});
    assert.ok(await document.getByRole('heading', {name: '处置历史'}).isVisible());
    await reader.close();
    await page.getByText('工位备份', {exact: true}).click();
    const snapshotReady = page.waitForEvent('download');
    await page.getByRole('link', {name:'下载整台工位备份'}).click();
    const snapshot = await snapshotReady;
    const backup = path.join(dir, '换机前备份.sqlite3');
    await snapshot.saveAs(backup);
    const savedBytes = await readFile(backup);
    const workFile = path.join(dir, '接收站.sqlite3');
    const receiver = spawn('python', ['-u', 'app.py', '--restore-from', backup, '--db', workFile, '--port', '0'], {
      cwd: path.resolve(__dirname, '..'), windowsHide: true, stdio: ['ignore','pipe','inherit'],
      env: {...process.env, PYTHONIOENCODING: 'utf-8'},
    });
    const closed = once(receiver, 'exit');
    const output = createInterface({input: receiver.stdout});
    try {
      let address;
      for await (const line of output) {
        const match = line.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (match) { address = match[0]; break; }
      }
      assert.ok(address, '恢复命令应启动新工位');
      const copied = await browser.newPage();
      await copied.goto(address);
      await copied.getByLabel('记录范围').selectOption('closed');
      await copied.locator('#detail .badge').filter({hasText:'已结单'}).waitFor();
      assert.equal(await copied.locator('.history li').count(), 6);
      const records = async endpoint => (await copied.request.get(endpoint + '/api/records')).json();
      assert.deepEqual(await records(address), await records(url));
      await copied.getByText('交班留档', {exact:true}).click();
      assert.ok((await openArchivedFile(copied)).equals(archived));
      const change = await copied.request.post(address + '/api/action',{data:{
        id:'INS-107', revision:0, action:'recheck', operator:'Receiver', sampled:10, defective:0, note:'接收工位复检',
      }});
      assert.ok(change.ok());
      assert.equal((await records(address)).find(r => r.record_id === 'INS-107').state, '待确认');
      assert.equal((await records(url)).find(r => r.record_id === 'INS-107').state, '待复检');
      assert.ok(savedBytes.equals(await readFile(backup)));
      await copied.close();
    } finally {
      output.close();
      receiver.kill();
      await closed;
    }
    const importFixture = (id) => ({
      name: id + '.csv', mimeType: 'text/csv',
      buffer: Buffer.from(chineseHeader + id + ',包装线,LOT-' + id + ',中,Lin,8,1,label,2026-12-29\n'),
    });
    let releaseResponse, signalCommit;
    const heldResponse = new Promise(resolve => { releaseResponse = resolve; });
    const recorded = new Promise(resolve => { signalCommit = resolve; });
    const delayImport = async route => {
      const response = await route.fetch();
      signalCommit(response.ok());
      await heldResponse;
      await route.fulfill({response});
    };
    await page.route('**/api/import', delayImport);
    try {
      await page.getByRole('button', {name:'导入抽检', exact:true}).click();
      await page.locator('#file').setInputFiles(importFixture('DELAYED'));
      await page.getByRole('button', {name:'确认导入'}).click();
      assert.ok(await recorded);
      assert.ok(await page.locator('#file').isDisabled());
      await page.getByRole('button', {name:'关闭', exact:true}).click();
      await page.getByRole('button', {name:'导入抽检', exact:true}).click();
      await page.locator('#file').setInputFiles(importFixture('NEW-FILE'));
      await page.locator('#excerpt').getByText(/NEW-FILE/).waitFor();
      const originalResponse = page.waitForResponse(response =>
        response.url().endsWith('/api/import') && response.request().method() === 'POST');
      releaseResponse();
      await originalResponse;
      await page.locator('#flash').getByText(/已导入 1 条抽检记录/).waitFor();
      assert.ok(await page.locator('#dialog').isVisible());
      assert.ok(await page.getByRole('button', {name:'确认导入'}).isEnabled());
      assert.match(await page.locator('#excerpt').innerText(), /NEW-FILE/);
      await page.getByRole('button', {name:'关闭', exact:true}).click();
    } finally {
      releaseResponse();
      await page.unroute('**/api/import', delayImport);
    }
    await page.getByLabel('产线', {exact:true}).selectOption('包装线');
    if (await page.locator('#handoffArchive').isHidden())
      await page.getByRole('button', {name:'交班留档',exact:true}).click();
    await page.getByLabel('交班人', {exact:true}).fill('晚班交班人');
    await page.getByRole('button', {name:'保存交班清单'}).click();
    await page.locator('#archiveReceipt').getByText(/已保存交班留档 #2/).waitFor();
    const searchArchive = async (id) => {
      const form = page.getByRole('search', {name:'查找交班留档'});
      await form.getByLabel('查找留档').fill('#' + id);
      await form.getByLabel('保存日期').fill('');
      await form.getByRole('button', {name:'查询留档'}).click();
      return page.getByRole('checkbox', {name:'选为对照 #' + id,exact:true});
    };
    await (await searchArchive(1)).check();
    await (await searchArchive(2)).check();
    await page.getByRole('button', {name:'对照所选留档'}).click();
    await page.locator('#archiveCompareStatus').getByText('已对照 #1 与 #2。',{exact:true}).waitFor();
    const compared = page.locator('#archiveCompareResults');
    await compared.getByText('只在较早留档（1）',{exact:true}).click();
    await compared.getByText(/QC-1 · 包装线 · B-1/).waitFor();
    await compared.getByText(/只在较晚留档（/).click();
    await compared.getByText(/DELAYED · 包装线 · LOT-DELAYED/).waitFor();
    const older = compared.getByRole('link', {name:'下载较早留档 #1',exact:true});
    const oldResponse = await page.request.get(new URL(await older.getAttribute('href'),url).href);
    assert.ok((await oldResponse.body()).equals(archived));
    const comparisonDownload = page.waitForEvent('download');
    await compared.getByRole('link', {name:'下载留档对照报告',exact:true}).click();
    const downloadedReport = await comparisonDownload;
    const digest = createHash('sha256').update(archived).digest('hex');
    assert.match(downloadedReport.suggestedFilename(), /交班留档对照-1-2\.html$/);
    const reportFile = path.join(dir, 'comparison.html');
    await downloadedReport.saveAs(reportFile);
    const offlineContext = await browser.newContext({offline:true, viewport:{width:390,height:844}});
    try {
      const reader = await offlineContext.newPage();
      await reader.goto(pathToFileURL(reportFile).href);
      await reader.getByRole('heading', {name:'交班留档对照 #1 与 #2',exact:true}).waitFor();
      await reader.getByText(digest,{exact:true}).waitFor();
      await reader.getByRole('cell', {name:'QC-1',exact:true}).waitFor();
      await reader.getByRole('cell', {name:'DELAYED',exact:true}).waitFor();
      assert.ok(await reader.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    } finally {
      await offlineContext.close();
    }
    await page.getByRole('button', {name:'清空所选留档'}).click();
    assert.ok(await page.getByRole('button', {name:'对照所选留档'}).isDisabled());
    assert.equal(await compared.locator('details').count(), 0);
    await page.getByRole('button', {name:'导入抽检',exact:true}).click();
    const race = importFixture('PREVIEW-RACE');
    await page.locator('#file').setInputFiles(race);
    await page.locator('#excerpt').getByText(/PREVIEW-RACE/).waitFor();
    const stored = await page.request.post(url+'/api/import',{
      data:{csv:race.buffer.toString('utf8').replace('LOT-PREVIEW-RACE','OTHER-LOT')},
    });
    assert.ok(stored.ok());
    await page.getByRole('button', {name:'确认导入'}).click();
    await page.locator('#preview').getByText(/PREVIEW-RACE 内容冲突/).waitFor();
    assert.ok(await page.getByRole('button', {name:'确认导入'}).isDisabled());
    await page.getByRole('button', {name:'关闭',exact:true}).click();
    console.log('CSV preview collected multiple row faults, declined a newly conflicting import, and kept retries for a lost response.');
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
