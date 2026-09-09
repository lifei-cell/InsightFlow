const token = location.hash.slice(1);
const set = (id, value) => { document.getElementById(id).textContent = value; };

async function load() {
  if (!token) return fail("分享链接无效");
  const response = await fetch("/api/v1/shared/analyses/resolve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  if (!response.ok) return fail("分享已失效或被撤销");
  const data = await response.json();
  set("question", data.question);
  set("summary", data.answer?.summary || "该分析需要进一步澄清");
  set("expiry", `有效期至 ${new Date(data.expires_at).toLocaleString()}`);
  document.getElementById("findings").replaceChildren(...(data.answer?.findings || []).map((finding) => {
    const item = document.createElement("li"); item.textContent = finding.text; return item;
  }));
  set("versions", `模型 ${data.versions.model_id}@${data.versions.model_version} · Prompt ${data.versions.prompt_id}@${data.versions.prompt_version}`);
  document.getElementById("evidence").replaceChildren(...data.evidence.map((evidence) => {
    const item = document.createElement("li");
    item.textContent = `${evidence.evidence_id} · ${evidence.row_count} 行 · ${evidence.evidence_hash}`;
    return item;
  }));
}

function fail(message) {
  set("question", message); set("summary", "请向分享者获取新的链接。"); set("expiry", "链接不可用");
}

load().catch(() => fail("分享内容加载失败"));
