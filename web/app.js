"use strict";
const $ = (id) => document.getElementById(id);
const escapeText = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        ch
      ],
  );
const badge = (state) =>
  '<span class="badge ' +
  (state === "待复检" ? "bad" : state === "复检未过" ? "fail" : "") +
  '">' +
  escapeText(state) +
  "</span>";
const drafts = new Map();
const draftStorageKey = "lotshift.recheck-drafts.v1";
const draftFields = ["operator", "sampled", "defective", "note"];
let draftScope;
let canPersistDrafts = false;
let warnedAboutDrafts = false;
const open = (row) => row.defective > 0 && row.state !== "已结单";
let rows = [],
  selected = "",
  page = 0,
  listRequest = 0,
  detailRequest = 0,
  importRequest = 0,
  csvText = "";
async function api(path, data) {
  const res = await fetch(
    path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        },
  );
  const result = await res.json();
  if (!res.ok) {
    const error = Error(result.error || "读取失败，请刷新");
    error.status = res.status;
    error.rowErrors = result.row_errors;
    error.rowErrorCount = result.error_count;
    throw error;
  }
  return result;
}
function notice(message) {
  $("flash").textContent = message;
}
async function restoreDrafts() {
  try {
    const { scope } = await api("/api/draft-session");
    if (typeof scope !== "string" || !scope) return;
    draftScope = scope;
    const saved = JSON.parse(sessionStorage.getItem(draftStorageKey));
    if (saved?.scope === scope && Array.isArray(saved.entries)) {
      for (const entry of saved.entries) {
        if (!Array.isArray(entry) || typeof entry[0] !== "string") continue;
        const [recordId, draft] = entry;
        if (Number.isSafeInteger(draft?.revision) && draft.revision >= 0 &&
          draftFields.every((field) => typeof draft.values?.[field] === "string")) {
          drafts.set(recordId, draft);
        }
      }
    } else if (saved !== null) {
      sessionStorage.removeItem(draftStorageKey);
    }
    canPersistDrafts = true;
  } catch {
    // A browser without session storage still supports memory-only drafts.
  }
}
function showDraftCount() {
  $("draftRange").textContent = "本页草稿（" + drafts.size + "）";
}
function persistDrafts() {
  showDraftCount();
  if (canPersistDrafts) {
    try {
      if (drafts.size) {
        sessionStorage.setItem(draftStorageKey, JSON.stringify({ scope: draftScope, entries: [...drafts] }));
      } else {
        sessionStorage.removeItem(draftStorageKey);
      }
      return;
    } catch {
      canPersistDrafts = false;
      // Avoid restoring an older draft after a failed write.
      try { sessionStorage.removeItem(draftStorageKey); } catch {}
    }
  }
  if (drafts.size && !warnedAboutDrafts) {
    notice("浏览器暂存不可用，刷新前请先登记或复制当前草稿。");
    warnedAboutDrafts = true;
  }
}
const draftsReady = restoreDrafts();
async function refresh() {
  const request = ++listRequest;
  const [latest] = await Promise.all([api("/api/records"), draftsReady]);
  if (request !== listRequest) return;
  // A detail read may have completed after this list query began.
  const displayed = new Map(rows.map((row) => [row.record_id, row]));
  rows = latest.map((row) => {
    const current = displayed.get(row.record_id);
    return current?.revision > row.revision ? current : row;
  });
  const old = $("line").value;
  const lines = [...new Set(rows.map((r) => r.line))].sort();
  $("line").replaceChildren(
    new Option("全部产线", ""),
    ...lines.map((x) => new Option(x, x)),
  );
  if (lines.includes(old)) $("line").value = old;
  await draw();
}
async function draw(knownDetail) {
  const line = $("line").value,
    term = $("search").value.trim().toLowerCase(),
    scope = $("scope").value;
  $("archiveLine").textContent = line || "全部产线";
  showDraftCount();
  const group = rows.filter((r) => !line || r.line === line);
  $("total").textContent = group.length;
  for (const [id, state] of Object.entries({
    pending: "待复检",
    failed: "复检未过",
    ready: "待确认",
  }))
    $(id).textContent = group.filter((r) => r.state === state).length;
  $("export").href = "/handoff.csv?line=" + encodeURIComponent(line);
  const matchesScope = {
    all: () => true,
    open,
    closed: (row) => row.state === "已结单",
    drafts: (row) => drafts.has(row.record_id),
  }[scope];
  const filtered = group.filter(
    (r) => matchesScope(r) && (r.lot + " " + r.record_id).toLowerCase().includes(term),
  );
  page = Math.max(0, Math.min(page, Math.ceil(filtered.length / 20) - 1));
  const view = filtered.slice(page * 20, page * 20 + 20);
  if (!view.some((r) => r.record_id === selected))
    selected = view[0]?.record_id || "";
  $("records").replaceChildren();
  if (!view.length) {
    const box = document.createElement("div");
    box.className = "empty";
    box.textContent = scope === "drafts" && !drafts.size
      ? "当前标签页暂无复检草稿。"
      : rows.length
        ? "当前条件下没有记录。可切换范围或搜索其他批次。"
        : "本工位尚无抽检记录。导入本班 CSV，或载入示例体验复检流程。";
    if (!rows.length && scope !== "drafts") {
      const b = document.createElement("button");
      b.textContent = "选择抽检数据";
      b.onclick = openImport;
      box.append(b);
    }
    $("records").append(box);
  }
  for (const r of view) {
    const b = document.createElement("button");
    b.className = "record" + (r.record_id === selected ? " selected" : "");
    b.setAttribute("aria-pressed", String(r.record_id === selected));
    b.innerHTML =
      '<span class="row-top"><b>' +
      escapeText(r.lot) +
      "</b>" +
      badge(r.state) +
      "</span><p>" +
      [r.line, r.record_id, r.defect || "抽检无异常"]
        .map(escapeText)
        .join(" · ") +
      "</p>";
    b.onclick = () => {
      selected = r.record_id;
      draw().catch((e) => notice(e.message));
    };
    $("records").append(b);
  }
  if (filtered.length > 20) {
    const box = document.createElement("div");
    box.className = "filters";
    for (const [caption, step, disabled] of [
      ["上一页", -1, page === 0],
      ["下一页", 1, (page + 1) * 20 >= filtered.length],
    ]) {
      const b = document.createElement("button");
      b.textContent = caption;
      b.disabled = disabled;
      b.onclick = () => {
        page += step;
        draw().catch((e) => notice(e.message));
      };
      box.append(b);
    }
    box.append(
      document.createTextNode(
        page + 1 + " / " + Math.ceil(filtered.length / 20),
      ),
    );
    $("records").append(box);
  }
  const request = ++detailRequest;
  const row = view.find((item) => item.record_id === selected);
  if (!row) {
    $("detail").innerHTML =
      '<div class="empty">选择一条抽检记录查看批次和处置历史。</div>';
    return;
  }
  $("detail").textContent = "正在读取…";
  let detail;
  try {
    detail = knownDetail?.record.record_id === row.record_id
      ? knownDetail
      : await api("/api/inspection?id=" + encodeURIComponent(row.record_id));
  } catch (error) {
    if (request === detailRequest) $("detail").textContent = error.message;
    return;
  }
  if (request !== detailRequest) return;
  const {record: r, events} = detail;
  if (r.revision !== row.revision) {
    rows = rows.map((item) => item === row ? r : item);
    if (scope === "open" && !open(r) && drafts.has(r.record_id)) {
      notice(r.record_id + " 已在其他窗口结单。可在「全部记录」中查看保留的草稿。");
    }
    return draw(detail);
  }
  const history = events
    .map(
      (e) =>
        "<li><b>" +
        escapeText(e.operator) +
        "</b> · " +
        (e.kind === "close"
          ? "确认结单"
          : "复检 " + e.sampled + " 件，不良 " + e.defective + " 件") +
        "<br>" +
        escapeText(e.note) +
        '<br><span class="small">' +
        escapeText(new Date(e.created).toLocaleString()) +
        "</span></li>",
    )
    .join("");
  $("detail").innerHTML =
    '<div class="content"><div class="row-top"><h3>' +
    escapeText(r.lot) +
    "</h3>" +
    badge(r.state) +
    '</div><p class="small">' +
    [r.inspected_on, r.line, r.shift, r.record_id, r.inspector]
      .map(escapeText)
      .join(" · ") +
    "</p><p>首检 " +
    r.sampled +
    " 件，发现 " +
    r.defective +
    " 件不良。" +
    escapeText(r.defect) +
    "</p><h4>处置历史</h4>" +
    (history
      ? '<ol class="history">' + history + "</ol>"
      : '<p class="small">暂无后续处置。</p>') +
    "</div>";
  const report = document.createElement("a");
  report.className = "btn";
  report.href = "/inspection.html?id=" + encodeURIComponent(r.record_id);
  report.textContent = "导出批次处置单";
  $("detail").firstElementChild.append(report);
  const draft = drafts.get(r.record_id);
  if (!open(r) && !draft) return;
  const form = document.createElement("form");
  form.className = "action-form";
  form.innerHTML =
    '<label>经办人<input name="operator" required maxlength="80"></label><div class="pair"><label>复检件数<input type="number" min="1" max="1000000" name="sampled"></label><label>复检不良数<input type="number" min="0" name="defective"></label></div><label>处置说明<textarea name="note" rows="2" maxlength="500" required></textarea></label><div class="actions"><button class="primary" name="op" value="recheck">登记复检</button>' +
    (r.state === "待确认"
      ? '<button name="op" value="close">确认结单</button>'
      : "") +
    "</div>";
  const actions = form.querySelector(".actions");
  const inputs = [...form.querySelectorAll("input,textarea")];
  let needsReview = Boolean(draft && draft.revision !== r.revision);
  if (draft) {
    for (const field of inputs) field.value = draft.values[field.name];
  }
  const saveDraft = () => {
    const values = Object.fromEntries(new FormData(form));
    if (Object.values(values).some(Boolean)) {
      drafts.set(r.record_id, { revision: needsReview ? draft.revision : r.revision, values });
    } else {
      drafts.delete(r.record_id);
    }
    persistDrafts();
  };
  form.oninput = saveDraft;
  if (needsReview || !open(r)) {
    const warning = document.createElement("p");
    warning.setAttribute("role", "status");
    const review = document.createElement("button");
    review.type = "button";
    if (open(r)) {
      warning.textContent = "其他窗口已更新这条记录。下方保留了此前填写的内容，请先核对上方的最新处置历史。";
      for (const button of actions.querySelectorAll("button")) button.disabled = true;
      review.textContent = "已核对最新记录，继续编辑";
      review.onclick = () => {
        needsReview = false;
        saveDraft();
        for (const button of actions.querySelectorAll("button")) button.disabled = false;
        warning.remove();
        review.remove();
      };
    } else {
      warning.textContent = "该记录已结单。下方内容是此窗口未提交的草稿，可复制留存。";
      for (const field of inputs) field.readOnly = true;
      actions.replaceChildren();
      review.textContent = "清除此条草稿";
      review.onclick = () => {
        drafts.delete(r.record_id);
        persistDrafts();
        if ($("scope").value === "drafts") draw().catch((error) => notice(error.message));
        else form.remove();
      };
    }
    form.prepend(warning, review);
  }
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (needsReview || !open(r)) return;
    const submittedDraft = drafts.get(r.record_id);
    const action = e.submitter?.value || "recheck";
    const data = Object.fromEntries(new FormData(form));
    if (action === "close" && (data.sampled || data.defective)) {
      notice("已填写新的复检数量。请先登记复检，再核对最新记录并确认结单。");
      return;
    }
    if (action === "recheck" && (!data.sampled || !data.defective)) {
      notice("请填写复检件数和不良数");
      return;
    }
    for (const b of form.querySelectorAll("button")) b.disabled = true;
    try {
      const result = await api("/api/action", {
        ...data,
        id: r.record_id,
        revision: r.revision,
        action,
      });
      if (drafts.get(r.record_id) === submittedDraft) {
        drafts.delete(r.record_id);
        persistDrafts();
      }
      notice(r.record_id + " 已更新为" + result.state);
      await refresh();
    } catch (err) {
      notice(err.message);
    } finally {
      for (const b of form.querySelectorAll("button")) b.disabled = false;
    }
  };
  $("detail").firstElementChild.append(form);
}
let archiveRequest = 0;
let archiveQuery = {};
function archiveDayBounds(day) {
  if (!day) return {};
  const start = new Date(day + "T00:00:00");
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  end.setHours(0, 0, 0, 0);
  return { date_start: start.toISOString(), date_end: end.toISOString() };
}
const archiveStorageKey = "lotshift.pending-handoff.v1";
let pendingArchive;
let savingArchive = false;
const chosenArchives = new Set();
let comparisonRequest = 0;
const archiveReady = draftsReady.then(() => {
  if (!draftScope) return;
  try {
    const saved = JSON.parse(sessionStorage.getItem(archiveStorageKey));
    const request = saved?.request;
    if (saved?.scope === draftScope && typeof request?.request_id === "string" &&
        typeof request.operator === "string" && typeof request.line === "string") {
      pendingArchive = request;
      showPendingArchive();
    } else if (saved !== null) sessionStorage.removeItem(archiveStorageKey);
  } catch {
    // Without session storage the retry stays available until the page closes.
  }
});
function rememberArchive(request) {
  pendingArchive = request;
  if (!draftScope) return false;
  try {
    if (request) {
      sessionStorage.setItem(archiveStorageKey, JSON.stringify({ scope: draftScope, request }));
    } else sessionStorage.removeItem(archiveStorageKey);
    return true;
  } catch {
    return false;
  }
}
function showPendingArchive() {
  $("pendingArchive").hidden = !pendingArchive || savingArchive;
  $("archivePendingText").textContent = pendingArchive
    ? "上次保存结果尚未确认 · " + (pendingArchive.line || "全部产线") + " · " + pendingArchive.operator
    : "";
}
function archiveDownload(identifier, label) {
  const link = document.createElement("a");
  link.className = "btn";
  link.href = "/handoff-archive.csv?id=" + identifier;
  link.textContent = label;
  link.download = "";
  return link;
}
function updateComparisonControls() {
  $("compareArchives").disabled = chosenArchives.size !== 2;
  $("clearArchiveComparison").disabled = !chosenArchives.size;
  for (const input of $("archiveItems").querySelectorAll('input[type="checkbox"]')) {
    input.checked = chosenArchives.has(Number(input.value));
    input.disabled = !input.checked && chosenArchives.size === 2;
  }
}
function resetComparison() {
  ++comparisonRequest;
  $("archiveCompareResults").replaceChildren();
  $("archiveCompareStatus").textContent = chosenArchives.size
    ? "已选 " + [...chosenArchives].map(id => "#" + id).join("、")
    : "请选择同一产线范围的两份留档。";
  updateComparisonControls();
}
function comparisonControl(item) {
  const label = document.createElement("label");
  label.className = "archive-choice";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.value = item.id;
  input.onchange = () => {
    if (input.checked) chosenArchives.add(item.id);
    else chosenArchives.delete(item.id);
    resetComparison();
  };
  label.append(input, "选为对照 #" + item.id);
  return label;
}
function appendComparisonGroup(container, title, records) {
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = title + "（" + records.length + "）";
  details.append(summary);
  if (records.length) {
    const list = document.createElement("ul");
    for (const record of records) {
      const entry = document.createElement("li");
      const name = document.createElement("strong");
      name.textContent = [record.record_id, record.line, record.lot, record.state].join(" · ");
      entry.append(name);
      if (record.fields) {
        const fields = document.createElement("ul");
        for (const field of record.fields) {
          const row = document.createElement("li");
          row.textContent = field.column + "　" + (field.before || "（空）") + " → " + (field.after || "（空）");
          fields.append(row);
        }
        entry.append(fields);
      }
      list.append(entry);
    }
    details.append(list);
  } else {
    const empty = document.createElement("p");
    empty.textContent = "没有这类记录。";
    details.append(empty);
  }
  container.append(details);
}
function drawComparison(result) {
  const container = $("archiveCompareResults");
  const sources = document.createElement("div");
  sources.className = "actions";
  const scope = document.createElement("p");
  scope.textContent = "产线范围　" + (result.earlier.line || "全部产线") + " · 未变化 " + result.unchanged + " 条";
  for (const [entry, title] of [[result.earlier, "较早留档"], [result.later, "较晚留档"]]) {
    sources.append(archiveDownload(entry.id, "下载" + title + " #" + entry.id));
  }
  const report = document.createElement("a");
  report.className = "btn";
  const args = new URLSearchParams({ first: result.earlier.id, second: result.later.id });
  report.href = "/handoff-comparison.html?" + args;
  report.textContent = "下载留档对照报告";
  report.download = "";
  sources.append(report);
  container.replaceChildren(scope, sources);
  appendComparisonGroup(container, "只在较早留档", result.earlier_only);
  appendComparisonGroup(container, "只在较晚留档", result.later_only);
  appendComparisonGroup(container, "字段有变化", result.changed);
  if (result.earlier_ambiguous.length || result.later_ambiguous.length) {
    const note = document.createElement("p");
    note.textContent = "部分记录号含 CSV 防公式前缀。请在原表核对，系统不自动配对。";
    container.append(note);
    appendComparisonGroup(container, "较早留档待核对记录号", result.earlier_ambiguous);
    appendComparisonGroup(container, "较晚留档待核对记录号", result.later_ambiguous);
  }
}
$("clearArchiveComparison").onclick = () => {
  chosenArchives.clear();
  resetComparison();
};
$("compareArchives").onclick = async () => {
  if (chosenArchives.size !== 2) return;
  const request = ++comparisonRequest;
  const [first, second] = chosenArchives;
  $("archiveCompareStatus").textContent = "正在读取所选两份留档…";
  $("archiveCompareResults").replaceChildren();
  try {
    const args = new URLSearchParams({ first, second });
    const result = await api("/api/handoff-comparison?" + args);
    if (request !== comparisonRequest) return;
    drawComparison(result);
    $("archiveCompareStatus").textContent =
      "已对照 #" + result.earlier.id + " 与 #" + result.later.id + "。";
  } catch (error) {
    if (request === comparisonRequest) $("archiveCompareStatus").textContent = error.message;
  }
};
async function loadArchives(before = 0) {
  const request = ++archiveRequest;
  const status = $("archiveStatus");
  try {
    const query = new URLSearchParams({before: String(before), ...archiveQuery});
    const {items, next_before} = await api("/api/handoffs?" + query);
    if (request !== archiveRequest) return;
    const entries = items.map((item) => {
      const row = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = [
        "#" + item.id,
        new Date(item.created).toLocaleString(),
        item.line || "全部产线",
        item.operator,
        item.record_count + " 条未结记录",
      ].join(" · ");
      row.append(label, archiveDownload(item.id, "下载留档 CSV"), comparisonControl(item));
      return row;
    });
    $("archiveItems").replaceChildren(...entries);
    updateComparisonControls();
    $("latestArchives").hidden = before === 0;
    $("olderArchives").hidden = next_before === null;
    $("olderArchives").onclick = () => loadArchives(next_before);
    if (!entries.length) status.textContent = archiveQuery.q || archiveQuery.date_start
      ? "没有符合条件的交班留档。" : "本工位暂无交班留档。";
    else status.textContent = "";
  } catch (error) {
    if (request === archiveRequest) status.textContent = error.message;
  }
}
$("toggleArchive").onclick = () => {
  const panel = $("handoffArchive");
  panel.hidden = !panel.hidden;
  $("toggleArchive").setAttribute("aria-expanded", String(!panel.hidden));
  if (!panel.hidden) {
    $("archiveForm").elements.operator.focus();
    loadArchives();
  }
};
$("latestArchives").onclick = () => loadArchives();
$("archiveSearch").onsubmit = (event) => {
  event.preventDefault();
  try {
    archiveQuery = { q: $("archiveQuery").value.trim(), ...archiveDayBounds($("archiveDate").value) };
  } catch {
    $("archiveStatus").textContent = "请选择有效的保存日期。";
    return;
  }
  $("archiveItems").replaceChildren();
  $("latestArchives").hidden = true;
  $("olderArchives").hidden = true;
  $("archiveStatus").textContent = "正在查找留档…";
  loadArchives();
};
async function saveArchive(request) {
  if (!request || savingArchive) return;
  savingArchive = true;
  const receipt = $("archiveReceipt");
  const button = $("archiveForm").querySelector("button");
  button.disabled = true;
  const stored = rememberArchive(request);
  showPendingArchive();
  receipt.textContent = "正在保存交班留档…";
  try {
    const item = await api("/api/handoffs", request);
    rememberArchive(undefined);
    await loadArchives();
    receipt.textContent = "已保存交班留档 #" + item.id + "，共 " + item.record_count + " 条未结记录。";
    if (archiveQuery.q || archiveQuery.date_start)
      receipt.append(" ", archiveDownload(item.id, "下载本次留档"));
  } catch (error) {
    if (error.status === 400 || error.status === 409) {
      rememberArchive(undefined);
      receipt.textContent = error.message;
    } else {
      receipt.textContent = "暂未收到保存结果，可重试上次留档。" +
        (stored ? "" : "当前浏览器无法暂存，请在刷新前重试。");
    }
  } finally {
    savingArchive = false;
    button.disabled = false;
    showPendingArchive();
  }
}
$("archiveForm").onsubmit = async (event) => {
  event.preventDefault();
  const operator = $("archiveForm").elements.operator.value.trim();
  const line = $("line").value;
  await archiveReady;
  const previous = pendingArchive;
  return saveArchive(previous?.operator === operator && previous.line === line
    ? previous : { operator, line, request_id: crypto.randomUUID() });
};
$("retryArchive").onclick = () => saveArchive(pendingArchive);

function importErrors(error) {
  const list = $("previewErrors");
  const items = error?.rowErrors || [];
  list.hidden = items.length < 2;
  list.replaceChildren(...(list.hidden ? [] : items.map(message => {
    const entry = document.createElement("li");
    entry.textContent = message;
    return entry;
  })));
  if (error) {
    const count = error.rowErrorCount || items.length;
    $("preview").textContent = list.hidden ? error.message :
      "发现 " + count + " 处需修正" +
      (count > items.length ? "，以下列出前 " + items.length + " 处。" : "。");
  }
}
function setImportInputs(disabled) {
  for (const id of ["file", "encoding", "sample"]) $(id).disabled = disabled;
}
function openImport() {
  ++importRequest;
  setImportInputs(false);
  csvText = "";
  $("file").value = "";
  $("encoding").value = "utf-8";
  $("excerpt").hidden = true;
  $("confirmImport").disabled = true;
  $("preview").textContent = "尚未选择数据";
  importErrors();
  $("dialog").showModal();
}
async function preview(read) {
  const token = ++importRequest;
  csvText = "";
  $("confirmImport").disabled = true;
  $("preview").textContent = "正在读取…";
  importErrors();
  $("excerpt").hidden = true;
  try {
    const value = await read();
    const result = await api("/api/preview", { csv: value });
    if (token !== importRequest) return;
    csvText = value;
    $("excerpt").textContent = value.slice(0, 600).split(/\r\n|\r|\n/).slice(0, 4).join("\n");
    $("excerpt").hidden = false;
    $("preview").textContent =
      "新增 " +
      result.added +
      " 条 · 异常 " +
      result.issues +
      " 条 · 已有 " +
      result.repeated +
      " 条";
    $("confirmImport").disabled = result.added === 0;
  } catch (e) {
    if (token === importRequest) importErrors(e);
  }
}
function previewFile() {
  const file = $("file").files[0];
  if (!file) return;
  const encoding = $("encoding").value;
  preview(async () => {
    const bytes = await file.arrayBuffer();
    try {
      return new TextDecoder(encoding, { fatal: true }).decode(bytes);
    } catch {
      throw Error("文件与所选编码不匹配。请核对导出编码后重新选择，或将原表另存为 UTF-8 CSV。");
    }
  });
}
$("file").onchange = previewFile;
$("encoding").onchange = previewFile;
$("sample").onclick = () => {
  $("file").value = "";
  $("encoding").value = "utf-8";
  preview(async () => {
    const r = await fetch("/sample.csv");
    if (!r.ok) throw Error("示例读取失败");
    return r.text();
  });
};
$("import").onclick = openImport;
$("confirmImport").onclick = async () => {
  const submit = $("confirmImport");
  if (submit.disabled || !csvText) return;
  const request = importRequest;
  const currentDialog = () => request === importRequest && $("dialog").open;
  submit.disabled = true;
  setImportInputs(true);
  $("preview").textContent = "正在提交这份抽检表…";
  let result;
  try {
    result = await api("/api/import", { csv: csvText });
  } catch (error) {
    const message = "未取得成功的导入结果。可重试同一份文件。 " + error.message;
    if (currentDialog() && (error.status === 400 || error.status === 409)) {
      csvText = "";
      importErrors(error);
    } else if (currentDialog()) $("preview").textContent = message;
    else notice(message);
    return;
  } finally {
    if (currentDialog()) {
      setImportInputs(false);
      submit.disabled = !csvText;
    }
  }
  if (currentDialog()) {
    $("dialog").close();
    page = 0;
  }
  const summary = "已导入 " + result.added + " 条抽检记录，新增 " + result.issues + " 张复检单。" +
    (result.repeated ? " 已有 " + result.repeated + " 条相同记录。" : "");
  notice(summary);
  try {
    await refresh();
  } catch (error) {
    notice(summary + " 台账暂未刷新，可点击「刷新记录」。 " + error.message);
  }
};
for (const id of ["line", "scope", "search"])
  $(id).addEventListener("input", () => {
    page = 0;
    draw().catch((e) => notice(e.message));
  });
$("reload").onclick = () => refresh().catch((e) => notice(e.message));
refresh().catch((e) => notice(e.message));

window.addEventListener("beforeunload", (event) => {
  if (!canPersistDrafts && drafts.size) event.preventDefault();
});
