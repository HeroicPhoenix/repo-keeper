"use strict";

const labels = {
  overview: "备份概览", history: "运行历史", schedule: "定时设置",
  start: "开始运行", discover: "扫描 GitHub", discovered: "发现仓库",
  fetch: "拉取代码", archive: "检查与打包", retry: "等待重试", updated: "已备份",
  unchanged: "无变化", empty: "空仓库", failed: "失败", missing: "仓库不可见",
  dependency: "依赖提醒", error: "运行错误", finish: "运行结束",
};
const weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const view = document.querySelector("#view");
const dialog = document.querySelector("#details");
let state, historyPage = 1, pagedHistory, noticeTimer, refreshing = false, runSubmitting = false;
let formDirty = false;

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, char =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}
function page() {
  const value = location.hash.slice(1);
  return ["overview", "history", "schedule"].includes(value) ? value : "overview";
}
function date(value, options = { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", { ...options, hourCycle: "h23",
    timeZone: state?.schedule.timezone || "Asia/Shanghai" }).format(new Date(value));
}
function bytes(size) {
  if (size == null) return "—";
  let unit = 0;
  const units = ["B", "KB", "MB", "GB", "TB"];
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit++; }
  return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 }).format(size) + " " + units[unit];
}
function duration(start, end) {
  const seconds = Math.max(0, Math.round((new Date(end) - new Date(start)) / 1000));
  if (seconds < 60) return seconds + " 秒";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分 " + seconds % 60 + " 秒";
  return Math.floor(seconds / 3600) + " 小时 " + Math.floor((seconds % 3600) / 60) + " 分";
}
function pill(label, style = "") { return `<span class="pill ${style}">${esc(label)}</span>`; }
function result(ok) { return ok ? pill("成功", "good") : pill("有异常", "bad"); }
function empty(message) { return `<div class="load-empty">${esc(message)}</div>`; }
function trigger(value) { return ({ scheduled: "定时", manual: "手动" }[value] || "—"); }
function headline(title, text, action = "") {
  return `<div class="headline"><div><h1>${title}</h1><p>${text}</p></div>${action}</div>`;
}
function metric(label, value, hint) {
  return `<article class="metric"><span class="label">${label}</span><strong>${esc(value)}</strong><small>${esc(hint)}</small></article>`;
}
function scheduleCaption(settings) {
  if (settings.frequency === "interval") return `每 ${settings.hours} 小时 · 以 ${settings.time} 为基准`;
  if (settings.frequency === "weekly") return `每${weekdays[settings.weekday]} ${settings.time}`;
  return `每天 ${settings.time}`;
}
function logs(events) {
  if (!events?.length) return empty("暂无日志");
  return `<ol class="logs" aria-label="运行日志">${events.map(event => `<li>
    <time datetime="${esc(event.at)}">${date(event.at, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
    <b class="${event.level === "error" || event.level === "warning" ? event.level : ""}">${esc(labels[event.action] || event.action)}</b>
    <div>${esc(event.repo)}${event.detail ? `<small>${esc(event.detail)}</small>` : ""}</div>
  </li>`).join("")}</ol>`;
}
function table(rows) {
  if (!rows.length) return empty("暂无运行记录。可在概览中立即检查并备份。");
  return `<div class="table-wrap"><table><thead><tr>
    <th>开始时间</th><th>状态</th><th>触发方式</th><th>扫描</th><th>已备份</th><th>失败</th><th>写入</th><th>用时</th><th>详情</th>
  </tr></thead><tbody>${rows.map(run => `<tr>
    <td>${date(run.start, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}</td>
    <td>${result(run.ok)}</td><td>${trigger(run.trigger)}</td><td>${run.discovered ?? "—"}</td>
    <td>${run.counts.updated}</td><td>${run.counts.failed}</td><td>${bytes(run.published_bytes)}</td>
    <td>${duration(run.start, run.end)}</td>
    <td><button class="plain" data-run="${esc(run.id)}">查看</button></td>
  </tr>`).join("")}</tbody></table></div>`;
}
function chart(rows) {
  if (!rows.length) return empty("完成备份后显示运行趋势");
  const max = Math.max(1, ...rows.map(run => run.counts.updated));
  return `<div class="chart">${rows.slice().reverse().map(run => {
    const tip = date(run.start) + " · " + run.counts.updated + " 个仓库已备份";
    return `<button class="bar-slot" data-run="${esc(run.id)}" title="${esc(tip)}" aria-label="${esc(tip)}">
      <b>${run.counts.updated}</b><span class="bar-track"><span class="bar ${run.ok ? "" : "bad"}" style="--height:${Math.max(4, run.counts.updated / max * 100)}%"></span></span>
      <time>${date(run.start, { month: "2-digit", day: "2-digit" })}</time>
    </button>`;
  }).join("")}</div>`;
}
function overview() {
  const rows = state.history.rows, recent = rows[0], live = state.active;
  const waiting = state.queued || runSubmitting;
  const action = `<button class="button" id="run-now" ${live || waiting ? "disabled" : ""}>▶ <span>${live ? "正在备份" : waiting ? "等待启动" : "立即检查并备份"}</span></button>`;
  const livePanel = live ? `<section class="panel live-panel"><div class="section-head">
    <div><h2>当前运行</h2><p>${date(live.start)} · 已处理 ${live.completed} 个仓库</p></div>
    ${pill("运行中", "live")}</div>${logs(live.events.slice().reverse())}</section>` : "";
  return headline("备份概览", "查看 GitHub 仓库的拉取、归档和写入情况，可随时检查并备份。", action) +
    `<div class="metrics">
      ${metric("扫描仓库", recent?.discovered ?? "—", recent ? "最近一次运行" : "等待首次运行")}
      ${metric("已备份", recent?.counts.updated ?? "—", recent ? "无变化 " + recent.counts.unchanged + " 个" : "暂无数据")}
      ${metric("失败仓库", recent?.counts.failed ?? "—", recent ? "不可见 " + recent.missing + " 个" : "暂无数据")}
      ${metric("新增写入", bytes(recent?.published_bytes), "本次新增备份文件")}
    </div>
    ${livePanel}
    <div class="columns">
      <section class="panel"><div class="section-head"><div><h2>备份趋势</h2><p>最近 10 次运行 · 每次新增备份的仓库数</p></div></div>${chart(rows.slice(0, 10))}</section>
      <section class="panel"><h2>下次备份</h2><div class="next-time">${state.schedule.due ? "等待调度" : date(state.schedule.next_run)}</div>
      <p class="schedule-note">${esc(scheduleCaption(state.schedule))}<br>${esc(state.schedule.timezone)}</p>
      <a class="button light" href="#schedule">调整定时 →</a></section>
    </div>
    <section class="panel"><div class="section-head"><div><h2>最近运行</h2><p>打开任一记录查看仓库结果和日志</p></div><a class="button light" href="#history">全部记录 →</a></div>
    ${table(rows.slice(0, 5))}</section>`;
}
function history() {
  const data = historyPage === 1 ? state.history : pagedHistory;
  if (!data || data.page !== historyPage) return '<p class="loading">正在读取运行记录…</p>';
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  return headline("运行历史", "查看每次备份的仓库结果、用时和日志。") +
    `<section class="panel"><div class="section-head"><h2>全部运行</h2><p>${data.total} 条记录 · ${esc(state.schedule.timezone)}</p></div>
    ${table(data.rows)}
    <div class="pagination"><span>第 ${historyPage} / ${pages} 页</span><div>
      <button class="plain" data-page-number="${historyPage - 1}" ${historyPage <= 1 ? "disabled" : ""}>上一页</button>
      <button class="plain" data-page-number="${historyPage + 1}" ${historyPage >= pages ? "disabled" : ""}>下一页</button>
    </div></div></section>`;
}
function options(values, current) {
  return values.map(([value, label]) => `<option value="${esc(value)}" ${value === current ? "selected" : ""}>${label}</option>`).join("");
}
function settingsView() {
  const settings = state.schedule;
  return headline("定时设置", "设置自动备份的频率、时间和时区。") +
    `<section class="panel form-panel"><div class="section-head"><div><h2>自动备份计划</h2>
      <p id="next-preview">当前下次执行 · ${settings.due ? "等待调度" : date(settings.next_run)}</p></div></div>
    <form id="schedule-form">
      <div class="fields">
        <label>频率<select name="frequency">${options([["daily", "每天"], ["weekly", "每周"], ["interval", "每隔数小时"]], settings.frequency)}</select></label>
        <label id="hours-field" ${settings.frequency !== "interval" ? "hidden" : ""}>执行间隔<select name="hours">${options([1, 2, 3, 4, 6, 8, 12].map(h => [h, h + " 小时"]), settings.hours)}</select></label>
        <label id="weekday-field" ${settings.frequency !== "weekly" ? "hidden" : ""}>星期<select name="weekday">${options(weekdays.map((day, i) => [i, day]), settings.weekday)}</select></label>
        <label><span id="time-label">${settings.frequency === "interval" ? "基准时间" : "执行时间"}</span><input name="time" type="time" value="${esc(settings.time)}" required></label>
        <label>时区<input name="timezone" value="${esc(settings.timezone)}" placeholder="Asia/Shanghai" required></label>
      </div>
      <p>保存后从下一个计划时间执行。按小时运行时，以基准时间等间隔排布，全天执行。</p>
      <button class="button" type="submit">保存定时设置</button>
    </form></section>`;
}
function render(force = false) {
  if (!state) return;
  const current = page();
  document.querySelector("#crumb").textContent = labels[current];
  document.querySelectorAll("nav a").forEach(link => {
    if (link.dataset.page === current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (current === "schedule" && formDirty && !force) return;
  if (current === "history" && historyPage > 1 && !force) return;
  const focused = document.activeElement;
  // Background status refreshes should not interrupt keyboard navigation.
  if (!force && focused && view.contains(focused)) return;
  view.innerHTML = { overview, history, schedule: settingsView }[current]();
}
async function api(path, data) {
  const opts = data === undefined ? {} : { method: "POST", headers: {
    "Content-Type": "application/json", "X-Repo-Keeper": "dashboard",
  }, body: JSON.stringify(data) };
  const response = await fetch(path, opts);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "访问失败");
  return result;
}
function notice(message, error = false) {
  const node = document.querySelector("#notice");
  node.textContent = message;
  node.classList.toggle("error", error);
  node.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { node.hidden = true; }, 6500);
}
async function refresh(force = false) {
  if (refreshing) return;
  refreshing = true;
  const connection = document.querySelector("#connection");
  try {
    state = await api("/api/state");
    connection.textContent = state.active ? "备份运行中" : state.queued ? "备份已排队" : "服务已连接";
    connection.classList.remove("offline");
    render(force);
  } catch (error) {
    connection.textContent = "连接异常";
    connection.classList.add("offline");
    if (!state) view.innerHTML = empty(error.message);
  } finally { refreshing = false; }
}
async function openRun(id) {
  const body = document.querySelector("#detail-body");
  body.innerHTML = "<p>正在读取运行详情…</p>";
  if (!dialog.open) dialog.showModal();
  try {
    const run = await api("/api/runs/" + encodeURIComponent(id));
    body.innerHTML = `<div class="section-head"><p>${date(run.start)} · ${duration(run.start, run.end)} · 写入 ${bytes(run.published_bytes)}</p>${result(run.ok)}</div>
      ${run.error ? `<p class="notice error">${esc(run.error)}</p>` : ""}
      ${run.missing?.length ? `<p class="notice error">仓库不可见 · ${esc(run.missing.join("、"))}</p>` : ""}
      <h3>仓库结果</h3>
      ${run.projects?.length ? `<div class="table-wrap"><table><thead><tr><th>仓库</th><th>结果</th><th>新增写入</th><th>用时</th></tr></thead><tbody>
        ${run.projects.map(item => `<tr><td>${esc(item.name)}</td><td>${pill(labels[item.status], item.status === "failed" ? "bad" : item.status === "updated" ? "good" : "")}</td>
        <td>${bytes(item.published_bytes)}</td><td>${item.seconds ?? "—"} 秒</td></tr>`).join("")}
      </tbody></table></div>` : empty("此记录没有仓库结果")}
      <h3>运行日志</h3>${logs(run.events)}`;
  } catch (error) { body.innerHTML = empty(error.message); }
}
window.addEventListener("hashchange", () => {
  formDirty = false;
  historyPage = 1;
  render(true);
});
view.addEventListener("click", async event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.run) return openRun(button.dataset.run);
  if (button.dataset.pageNumber) {
    button.disabled = true;
    try {
      const next = Number(button.dataset.pageNumber);
      pagedHistory = await api("/api/history?page=" + next);
      if (page() !== "history") return;
      historyPage = next;
      render(true);
      view.querySelector(".pagination button:not(:disabled)")?.focus();
    } catch (error) { notice(error.message, true); button.disabled = false; }
  }
  if (button.id === "run-now" && !runSubmitting) {
    runSubmitting = true;
    render(true);
    try {
      await api("/api/run", {});
      state.queued = true;
      notice("已提交检查和备份任务");
    } catch (error) {
      notice(error.message, true);
    } finally {
      runSubmitting = false;
      render(true);
      await refresh(true);
    }
  }
});
view.addEventListener("input", event => {
  if (!event.target.closest("#schedule-form")) return;
  formDirty = true;
  if (event.target.name !== "frequency") return;
  const frequency = event.target.value;
  document.querySelector("#hours-field").hidden = frequency !== "interval";
  document.querySelector("#weekday-field").hidden = frequency !== "weekly";
  document.querySelector("#time-label").textContent = frequency === "interval" ? "基准时间" : "执行时间";
});
view.addEventListener("submit", async event => {
  if (event.target.id !== "schedule-form") return;
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.target));
  const button = event.target.querySelector("button");
  button.disabled = true;
  try {
    state.schedule = await api("/api/schedule", { ...values, hours: Number(values.hours),
      weekday: Number(values.weekday), timezone: values.timezone.trim() });
    formDirty = false;
    if (page() === "schedule") render(true);
    notice("定时设置已保存");
  } catch (error) { notice(error.message, true); button.disabled = false; }
});
document.querySelector("#close-details").addEventListener("click", () => dialog.close());
refresh();
setInterval(refresh, 4000);
