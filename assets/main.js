"use strict";

const byId = id => document.getElementById(id);
const form = byId("audit-form");
const notice = byId("notice");
const maxBytes = 1024 * 1024;
const labels = {
  in_range: "范围内", below: "低于下限", above: "高于上限", conflict: "同 ID 冲突",
  missing: "缺测", invalid_temperature: "无效温度", invalid_time: "无效时间",
};
let current = null;

function setNotice(message, error = false) {
  notice.textContent = message;
  notice.classList.toggle("error", error);
}

function isExcursion(status) { return status === "above" || status === "below"; }

function renderRows() {
  if (!current) return;
  const mode = byId("filter").value;
  const matches = current.records.filter(r => mode === "all" ||
    (mode === "excursion" ? isExcursion(r.status) : r.status !== "in_range" && !isExcursion(r.status)));
  // A complete report is always exportable; keep large result tables responsive.
  const limit = 200;
  const frag = document.createDocumentFragment();
  for (const r of matches.slice(0, limit)) {
    const row = document.createElement("tr");
    const values = [
      r.record_id,
      r.readings.map(value => value.shipment_id + " / " + (value.recorded_at_local || "—")).join("\n"),
      r.readings.map(value => value.temp_c || "—").join("\n"),
      labels[r.status],
      r.source_lines.join(", "),
    ];
    for (const [i, value] of values.entries()) {
      const cell = row.insertCell();
      cell.textContent = value;
      if (i === 3 && r.status !== "in_range") cell.className = "alert";
    }
    frag.append(row);
  }
  byId("rows").replaceChildren(frag);
  byId("shown").textContent = matches.length > limit
    ? `匹配 ${matches.length} 条，预览前 ${limit} 条；导出可查看全部。`
    : `显示 ${matches.length} 条记录`;
}

function renderReport(result, sourceName, simulated) {
  current = {...result, input_name: sourceName, simulated};
  const s = result.summary;
  const {numerator, denominator} = result.rate;
  byId("evaluated").textContent = s.evaluated;
  byId("out").textContent = s.out_of_range;
  byId("review").textContent = s.needs_review;
  byId("rate").textContent = denominator ? ((numerator / denominator) * 100).toFixed(1) + "%" : "—";
  byId("counts").textContent = `原始 ${s.raw_rows} 行｜重复 ${s.duplicates} 行｜记录 ID ${s.record_ids} 个｜超限率：${numerator}/${denominator}（仅可判定记录）`;
  byId("filter").value = "all";
  renderRows();
  byId("report").hidden = false;
  byId("export").disabled = false;
  const t = result.threshold;
  const limits = t.lower == null ? `≤ ${t.upper} °C` : `${t.lower} 至 ${t.upper} °C`;
  setNotice(`${simulated ? "模拟样例：" : "文件："}${sourceName} ｜ ${limits} ｜ 源时区未知`);
}

async function run(sample) {
  const file = byId("source").files[0];
  const lower = sample ? "" : byId("lower").value.trim();
  const upper = sample ? "4" : byId("upper").value.trim();
  current = null;
  byId("report").hidden = true;
  byId("export").disabled = true;
  const controls = ["sample", "run", "source", "upper", "lower"].map(byId);
  controls.forEach(c => { c.disabled = true; });
  setNotice("正在审核…");
  try {
    let csv;
    if (sample) {
      const response = await fetch("/examples/handover-sample.csv");
      if (!response.ok) throw new Error("无法加载样例 CSV。");
      csv = await response.text();
    } else {
      if (!file) throw new Error("请选择一份 CSV。");
      if (file.size > maxBytes) throw new Error("CSV 文件不能超过 1 MiB。");
      try {
        csv = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(await file.arrayBuffer());
      } catch {
        throw new Error("无法读取 CSV，请确认文件使用 UTF-8 编码。");
      }
    }
    const response = await fetch("/api/audit", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({csv, lower, upper})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || "审核未完成。");
    renderReport(data, sample ? "handover-sample.csv" : file.name, sample);
  } catch (error) {
    setNotice(error.message || "无法读取本地服务。", true);
  } finally {
    controls.forEach(c => { c.disabled = false; });
  }
}

form.addEventListener("submit", event => { event.preventDefault(); void run(false); });
byId("sample").addEventListener("click", () => void run(true));
byId("filter").addEventListener("change", renderRows);
for (const id of ["source", "lower", "upper"]) {
  byId(id).addEventListener("input", () => {
    if (!current) return;
    current = null;
    byId("report").hidden = true;
    byId("export").disabled = true;
    setNotice("输入已变更。请重新生成审核结果。");
  });
}
byId("export").addEventListener("click", () => {
  if (!current) return;
  const content = JSON.stringify(current, null, 2) + "\n";
  const url = URL.createObjectURL(new Blob([content], {type: "application/json"}));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "cold-chain-audit.json";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
