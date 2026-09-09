const state = { token: sessionStorage.getItem("insightflow-token") || "", run: null, metrics: [] };
const $ = (id) => document.getElementById(id);

function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  setTimeout(() => $("toast").classList.remove("show"), 2600);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `请求失败（${response.status}）`);
  }
  if (response.status === 204) return null;
  return response.json();
}

async function connect() {
  state.token = $("token").value.trim();
  sessionStorage.setItem("insightflow-token", state.token);
  try {
    const catalog = await api("/api/v1/semantic/metrics");
    state.metrics = catalog.metrics;
    $("connection").textContent = "已连接";
    $("connection").style.color = "var(--accent)";
    fillMetrics();
    await Promise.all([loadHistory(), loadFavorites(), loadSubscriptions()]);
    await checkDueSubscriptions();
  } catch (error) {
    $("connection").textContent = "连接失败";
    toast(error.message);
  }
}

async function ask(followup = false) {
  const question = $("question").value.trim();
  if (!question) return toast("请先输入业务问题");
  const body = { question, budget: { max_steps: 8, timeout_seconds: 120 } };
  if (followup && state.run) body.session_id = state.run.session_id;
  setBusy(true, "正在理解问题并执行受控分析…");
  try {
    let job = await api("/api/v1/agent/jobs", { method: "POST", body: JSON.stringify(body) });
    while (!["completed", "failed", "cancelled", "timed_out"].includes(job.status)) {
      await new Promise((resolve) => setTimeout(resolve, 450));
      job = await api(`/api/v1/agent/jobs/${job.job_id}`);
      $("message").textContent = job.progress.total_steps
        ? `已完成 ${job.progress.finished_steps}/${job.progress.total_steps} 个步骤`
        : "正在生成分析计划…";
    }
    if (job.status !== "completed") throw new Error(job.error_message || "分析未完成");
    state.run = await api(`/api/v1/agent/runs/${job.analysis_id}`);
    renderRun(state.run);
    await loadHistory();
  } catch (error) {
    toast(error.message);
  } finally {
    setBusy(false, "");
  }
}

function setBusy(busy, message) {
  $("ask").disabled = busy;
  $("follow").disabled = busy || !state.run;
  $("progress").classList.toggle("hidden", !busy);
  $("message").textContent = message;
}

function renderRun(run) {
  $("result-title").textContent = run.question;
  $("summary").textContent = run.response.answer?.summary || run.response.clarification?.message || "暂无结论";
  $("findings").replaceChildren(...(run.response.answer?.findings || []).map((finding) => {
    const item = document.createElement("li"); item.textContent = finding.text; return item;
  }));
  const version = run.versions;
  $("versions").replaceChildren(
    fact("模型", `${version.model_id}@${version.model_version}`),
    fact("Prompt", `${version.prompt_id}@${version.prompt_version}`),
    fact("目录", `${version.catalog_version} · ${version.catalog_hash.slice(0, 12)}…`),
  );
  $("evidence").replaceChildren(...run.response.evidence.map((e) => {
    const item = document.createElement("li");
    item.textContent = `${e.evidence_id} · ${e.row_count} 行 · ${e.evidence_hash.slice(0, 16)}…`;
    return item;
  }));
  $("result-actions").classList.remove("hidden");
  $("follow").disabled = false;
}

function fact(label, value) {
  const node = document.createElement("div");
  const strong = document.createElement("strong"); strong.textContent = `${label}：`;
  node.append(strong, document.createTextNode(value)); return node;
}

async function loadHistory() {
  const data = await api("/api/v1/agent/runs?limit=20");
  renderList("history", data.items, (item) => item.question, (item) => new Date(item.created_at).toLocaleString(), (item) => selectRun(item.analysis_id));
}

async function loadFavorites() {
  const data = await api("/api/v1/agent/favorites");
  renderList("favorites", data.items, (item) => item.run.question, (item) => item.favorite.note || "已收藏", (item) => selectRun(item.run.analysis_id));
}

async function selectRun(analysisId) {
  state.run = await api(`/api/v1/agent/runs/${analysisId}`);
  renderRun(state.run);
}

function renderList(target, items, title, meta, click) {
  const root = $(target); root.classList.toggle("muted", items.length === 0);
  if (!items.length) { root.textContent = "暂无记录"; return; }
  root.replaceChildren(...items.map((item) => {
    const row = document.createElement("div"); row.className = "list-item";
    const strong = document.createElement("strong"); strong.textContent = title(item);
    const small = document.createElement("small"); small.textContent = meta(item);
    row.append(strong, small); row.addEventListener("click", () => click(item)); return row;
  }));
}

function fillMetrics() {
  $("metric").replaceChildren(...state.metrics.map((metric) => {
    const option = document.createElement("option"); option.value = metric.id; option.textContent = `${metric.name} · ${metric.id}`; return option;
  }));
  explainMetric();
}

async function explainMetric() {
  if (!$("metric").value) return;
  const data = await api(`/api/v1/semantic/metrics/${$("metric").value}/explanation`);
  $("metric-detail").classList.remove("muted");
  $("metric-detail").textContent = `${data.metric.definition} 公式：${data.metric.formula}。单位：${data.metric.unit}。支持维度：${data.metric.dimensions.join("、")}。`;
}

async function feedback(rating) {
  if (!state.run) return;
  const comment = prompt(rating === 1 ? "补充评价（可选）" : "哪里需要改进？") || null;
  await api(`/api/v1/agent/runs/${state.run.analysis_id}/feedback`, {
    method: "POST", headers: { "Idempotency-Key": `workbench:${crypto.randomUUID()}` }, body: JSON.stringify({ rating, comment }),
  });
  toast("反馈已记录");
}

async function favorite() {
  if (!state.run) return;
  const note = prompt("收藏备注（可选）") || null;
  await api(`/api/v1/agent/runs/${state.run.analysis_id}/favorite`, { method: "PUT", body: JSON.stringify({ note }) });
  await loadFavorites(); toast("已收藏");
}

async function share() {
  if (!state.run) return;
  const data = await api(`/api/v1/agent/runs/${state.run.analysis_id}/shares`, { method: "POST", body: JSON.stringify({ expires_days: 7 }) });
  const url = `${location.origin}/shared#${data.token}`;
  await navigator.clipboard.writeText(url).catch(() => {});
  toast(`分享链接已创建并尝试复制：${url}`);
}

async function exportRun() {
  if (!state.run) return;
  const response = await fetch(`/api/v1/agent/runs/${state.run.analysis_id}/export?format=markdown`, { headers: { Authorization: `Bearer ${state.token}` } });
  if (!response.ok) return toast("导出失败");
  const link = document.createElement("a"); link.href = URL.createObjectURL(await response.blob());
  link.download = `analysis-${state.run.analysis_id}.md`; link.click(); URL.revokeObjectURL(link.href);
}

async function createSubscription() {
  const metric_id = $("metric").value;
  const name = $("sub-name").value.trim() || `${$("metric").selectedOptions[0].textContent} 异常`;
  await api("/api/v1/anomaly-subscriptions", { method: "POST", body: JSON.stringify({ name, metric_id, direction: "absolute", threshold_percent: Number($("sub-threshold").value), interval_hours: 24 }) });
  await loadSubscriptions(); toast("异常订阅已创建");
}

async function loadSubscriptions() {
  const items = await api("/api/v1/anomaly-subscriptions");
  renderList("subscriptions", items, (item) => item.name, (item) => `${item.metric_id} · 变化 ≥ ${item.threshold_percent}% · 点击立即检查`, checkSubscription);
}

async function checkDueSubscriptions() {
  const asOf = new Date().toISOString().slice(0, 10);
  const results = await api(`/api/v1/anomaly-subscriptions/check-due?as_of=${asOf}`, { method: "POST" });
  const triggered = results.filter((item) => item.triggered).length;
  if (triggered) toast(`发现 ${triggered} 个指标异常`);
}

async function checkSubscription(item) {
  const asOf = new Date().toISOString().slice(0, 10);
  const result = await api(`/api/v1/anomaly-subscriptions/${item.subscription_id}/check?as_of=${asOf}`, { method: "POST" });
  toast(result.triggered ? `检测到异常：变化 ${result.change_percent}%` : `当前变化 ${result.change_percent}%，未触发`);
}

$("token").value = state.token;
$("connect").addEventListener("click", connect);
$("ask").addEventListener("click", () => ask(false));
$("follow").addEventListener("click", () => ask(true));
$("refresh-history").addEventListener("click", loadHistory);
$("refresh-favorites").addEventListener("click", loadFavorites);
$("metric").addEventListener("change", explainMetric);
$("favorite").addEventListener("click", favorite);
$("positive").addEventListener("click", () => feedback(1));
$("negative").addEventListener("click", () => feedback(-1));
$("share").addEventListener("click", share);
$("export").addEventListener("click", exportRun);
$("create-sub").addEventListener("click", createSubscription);
if (state.token) connect();
