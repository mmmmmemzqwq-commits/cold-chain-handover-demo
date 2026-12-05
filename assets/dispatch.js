"use strict";

const el = id => document.getElementById(id);
const value = id => el(id).value;
const decisions = {above: "高于上限", below: "低于下限", in_range: "温区内"};
const stages = {in_transit: "运输中", arrived: "已到货 · 待卸货", unloaded: "已卸货 · 待签收", closed: "已归档"};
const monitor = {legacy: "旧台账 · 监测证据未核实", no_readings: "无测量记录", stale: "末段超出巡检间隔", gap: "测量时间线有缺口", covered: "未见超出巡检间隔"};
const outcomes = {accept: "接收", hold: "待复核", reject: "拒收"};
const eventNames = {dispatch: "派车装载", arrive: "登记到货", unload: "登记卸货", review: "异常处置", receipt: "确认交接", annotation: "补注"};
const samples = [["3", "模拟基线"], ["5.2", "模拟温度偏高"], ["5.5", "模拟偏高延续"], ["4", "模拟复测"]];
const fmt = new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "medium", hour12: false});
const time = iso => iso ? fmt.format(new Date(iso)) : "—";
const forms = ["dispatch-form", "reading-form", "review-form", "stage-form", "receipt-form", "annotation-form"];
let vehicles = [], trips = [], selected = null, material = null, busy = false, nextBatch = 0;
let receiptKey = null, readingDraft = null;

function node(tag, label, className) {
  const item = document.createElement(tag);
  if (label) item.textContent = label;
  if (className) item.className = className;
  return item;
}
function note(message, error = false) {
  el("op-note").textContent = message;
  el("op-note").classList.toggle("error", error);
}
async function api(path, payload) {
  const response = await fetch(path, payload === undefined ? undefined : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || "本机 API 未能完成请求。");
  return data;
}
function options(select, choices, preferred) {
  const old = preferred ?? select.value;
  select.replaceChildren(...choices.map(([v, label]) => new Option(label, v)));
  if (choices.some(([v]) => String(v) === String(old))) select.value = old;
}
function field(group, key, label, max, {numeric = false, required = true} = {}) {
  const input = node("input");
  input.id = group.id + "-" + key;
  input.name = key;
  input.maxLength = max;
  input.required = required;
  if (numeric) input.inputMode = "decimal";
  const desc = node("label", label);
  desc.htmlFor = input.id;
  const wrap = node("div", "", "field-cell");
  wrap.append(desc, input);
  return wrap;
}
function addBatch() {
  const fields = el("cargo-fields");
  if (fields.children.length >= 12) return;
  const group = node("fieldset", "", "cargo-group");
  group.id = "cargo-" + ++nextBatch;
  const grid = node("div", "", "form-pairs");
  const specs = [["batch_id", "批次号", 50], ["product", "品名", 80], ["qty", "数量", 32, true],
    ["unit", "单位", 12], ["weight_kg", "总重量 kg", 32, true], ["lower_c", "下限 °C", 32, true],
    ["upper_c", "上限 °C", 32, true]];
  specs.forEach(([key, label, max, numeric]) => grid.append(field(group, key, label, max, {numeric})));
  const remove = node("button", "移除此批", "secondary");
  remove.type = "button";
  remove.addEventListener("click", () => { group.remove(); showBatchButtons(); });
  group.append(node("legend"), grid, remove);
  fields.append(group);
  showBatchButtons();
}
function showBatchButtons() {
  const fields = [...el("cargo-fields").children];
  fields.forEach((g, index) => {
    g.querySelector("legend").textContent = "货物批次 " + (index + 1);
    g.querySelector("button").hidden = fields.length === 1;
  });
  el("add-batch").disabled = busy || fields.length >= 12;
}
function getTrip() { return trips.find(t => t.id === selected); }
function payloadFrom(group) {
  return Object.fromEntries([...group.querySelectorAll("input, select")].map(n => [n.name, n.value]));
}
function batches(trip) {
  return trip.legacy ? trip.cargo.map((product, index) => ({batch_id: "legacy-" + (index + 1), product})) : trip.cargo;
}
function clearMaterial() {
  material = null;
  el("assist-panel").hidden = true;
  el("assist-material").value = "";
}
function resetTripInputs() {
  receiptKey = null;
  readingDraft = null;
  forms.filter(id => id !== "dispatch-form").forEach(id => el(id).reset());
  el("timeline-box").open = false;
}
function selectTrip(id) {
  if (selected !== id) { selected = id; resetTripInputs(); }
  clearMaterial();
  render();
}
function pending(trip) {
  if (trip.open_alerts) return [0, `${trip.open_alerts} 组异常待处置`];
  if (trip.stage === "unloaded") return [1, trip.can_accept ? "核对批次并签收" : "证据待核实，待签收或异常结单"];
  if (trip.stage === "arrived") return [2, "登记卸货"];
  if (trip.monitoring.state !== "covered") return [3, monitor[trip.monitoring.state]];
  return [4, "监测在途 / 等待到货"];
}
function renderReceipt(trip) {
  const key = trip.stage === "unloaded" ? trip.id : null;
  const fields = el("receipt-fields");
  if (receiptKey !== key) {
    receiptKey = key;
    fields.replaceChildren();
    if (key !== null) batches(trip).forEach((b, index) => {
      const group = node("fieldset", "", "receipt-group");
      group.id = "receipt-lot-" + index;
      group.dataset.batch = b.batch_id;
      const legend = node("legend", `${b.batch_id} · ${b.product}${trip.legacy ? "" : " · 装货 " + b.qty + " " + b.unit}`);
      const grid = node("div", "", "form-pairs");
      const select = node("select");
      select.id = group.id + "-decision";
      select.name = "decision";
      select.required = true;
      const desc = node("label", "交接判定");
      desc.htmlFor = select.id;
      const cell = node("div", "", "field-cell");
      cell.append(desc, select);
      grid.append(cell, field(group, "received_qty", trip.legacy ? "实收数量（可空）" : "实收数量", 32,
        {numeric: true, required: !trip.legacy}));
      group.append(legend, grid, field(group, "note", "说明（待复核 / 拒收必填）", 300, {required: false}));
      select.addEventListener("change", () => {
        const qty = group.querySelector('[name="received_qty"]');
        if (select.value === "reject") qty.value = "0";
        group.querySelector('[name="note"]').required = ["hold", "reject"].includes(select.value);
      });
      fields.append(group);
    });
  }
  if (key !== null) {
    for (const select of fields.querySelectorAll("select")) {
      const choices = [["", "请选择"], ...(trip.can_accept ? [["accept", outcomes.accept]] : []),
        ["hold", outcomes.hold], ["reject", outcomes.reject]];
      if (select.options.length !== choices.length) options(select, choices);
    }
  }
  el("receipt-form").hidden = key === null;
  el("receipt-hint").textContent = trip.can_accept
    ? "现场核对实收数量后可接收。发现差异可选待复核或拒收，并写明原因。"
    : "当前不能正常接收：请核实缺测、最新读数或异常处置；也可如实登记待复核或拒收。";
  el("receipt-summary").hidden = !trip.receipt;
  if (trip.receipt) {
    el("receipt-person").textContent = `收货负责人：${trip.receipt.receiver} · ${time(trip.closed_at)}`;
    el("receipt-items").replaceChildren(...trip.receipt.items.map(item => node("li",
      `${item.batch_id} · ${outcomes[item.decision]} · 实收 ${item.received_qty || "未核实"}${item.note ? " · " + item.note : ""}`)));
  }
}
function renderEvidence(trip) {
  const events = trip.events.map(e => {
    const d = e.details;
    const target = d.target_kind ? ` · ${d.target_kind === "event" ? "事件" : "读数"} #${d.target_id}` : "";
    const linkedReadings = d.reading_ids ? ` · 读数 ${d.reading_ids.map(id => "#" + id).join("、")}` : "";
    return node("li", `事件 #${e.id} · ${eventNames[e.kind]} · ${time(e.recorded_at)}${target}${linkedReadings}` +
      ((d.operator || d.receiver) ? ` · ${d.operator || d.receiver}` : "") + (d.note ? ` · ${d.note}` : ""));
  });
  el("trip-events").replaceChildren(...(events.length ? events : [node("li", "旧台账未留存阶段事件。")]));
  const targets = [...trip.events].reverse().map(e => [`event:${e.id}`, `事件 #${e.id} · ${eventNames[e.kind]}`])
    .concat([...trip.readings].reverse().map(r => [`reading:${r.id}`, `读数 #${r.id} · ${r.temp_c} °C`]));
  el("annotation-form").hidden = !targets.length;
  options(el("op-annotation-target"), [["", "请选择记录"], ...targets]);
}
function renderTrip(trip) {
  const position = ["in_transit", "arrived", "unloaded", "closed"].indexOf(trip.stage);
  const steps = ["派车", "到货", "卸货", "交接归档"].map((label, i) => {
    const step = node("li", label, i < position ? "done" : i === position ? "current" : "");
    if (i === position) step.setAttribute("aria-current", "step");
    return step;
  });
  el("trip-steps").replaceChildren(...steps);
  el("trip-route").textContent = `${trip.origin} → ${trip.destination}${trip.simulated ? " · 模拟" : ""}`;
  el("trip-band").textContent = `${trip.vehicle_plate} · ${trip.lower_c} ～ ${trip.upper_c} °C · ` +
    (trip.legacy ? "旧载重未核实" : `${trip.total_weight_kg} / ${trip.capacity_snapshot_kg} kg`);
  el("trip-cargo").replaceChildren(...batches(trip).map(b => node("li", trip.legacy ? b.product :
    `${b.batch_id} · ${b.product} · ${b.qty} ${b.unit} / ${b.weight_kg} kg · ${b.lower_c}～${b.upper_c} °C`)));
  const m = trip.monitoring;
  el("trip-monitor").textContent = monitor[m.state] +
    (trip.sample_minutes ? ` · ${trip.sample_minutes} 分钟 · ${trip.probe}` : "") +
    (trip.latest_decision ? ` · 末次：${decisions[trip.latest_decision]}` : "");
  el("trip-gaps").replaceChildren(...m.gaps.slice(-3).map(g => node("li", `${time(g.after_at)} → ${time(g.before_at)}`)));
  if (m.gaps.length > 3) el("trip-gaps").append(node("li", `共 ${m.gaps.length} 段缺口，显示最近 3 段。`));

  el("reading-form").hidden = trip.status !== "active" || trip.legacy;
  el("reading-title").textContent = trip.simulated ? "录入模拟读数" : "录入手工读数";
  el("op-observed").required = trip.stage === "unloaded";
  el("op-replay").hidden = !trip.simulated || trip.stage === "unloaded";
  el("op-replay").disabled = busy || samples.every((_, i) => trip.readings.some(r => r.event_key === `scenario-${i + 1}`));
  const open = trip.incidents.filter(g => g.pending_reading_ids.length);
  el("review-form").hidden = trip.status !== "active" || !open.length;
  options(el("op-alert"), open.map(g => [g.id, `#${g.id} · ${decisions[g.decision]} · ${g.pending_reading_ids.length} 条待处置`]));
  const rows = document.createDocumentFragment();
  for (const r of trip.readings.slice(-75).reverse()) {
    const row = document.createElement("tr");
    const source = {manual: "手工实测", replay: "模拟回放", legacy: "旧台账"}[r.source];
    const detail = [r.note, r.review_note ? `已处置：${r.review_note}${r.review_event_id ? "（事件 #" + r.review_event_id + "）" : ""}` : null].filter(Boolean).join("\n");
    const columns = ["#" + r.id, `${time(r.observed_at)}\n${time(r.recorded_at)}`,
      source + (r.probe ? "\n" + r.probe : ""), r.temp_c, decisions[r.decision], detail || "—"];
    columns.forEach((item, i) => row.append(node("td", item, i === 4 && r.decision !== "in_range" ? "alert" : "")));
    rows.append(row);
  }
  el("trip-readings").replaceChildren(rows);
  el("reading-count").textContent = `${trip.readings.length} 条 · ${trip.readings.length > 75 ? "只显示最近 75 条 · " : ""}${trip.open_alerts} 组待处置`;
  el("stage-form").hidden = !["in_transit", "arrived"].includes(trip.stage);
  const arrival = trip.stage === "in_transit";
  el("stage-title").textContent = arrival ? "运输节点 · 到货" : "运输节点 · 卸货";
  el("op-stage").textContent = arrival ? "确认车辆已到货" : "确认已完成卸货";
  renderReceipt(trip);
  renderEvidence(trip);
}
function render() {
  const simulated = value("work-mode") === "simulated";
  const available = vehicles.filter(v => v.status === "available");
  const dispatchable = available.filter(v => v.capacity_kg !== null);
  const visible = trips.filter(t => !!t.simulated === simulated);
  const active = visible.filter(t => t.status === "active");
  el("v-total").textContent = dispatchable.length;
  el("t-active").textContent = active.length;
  el("t-monitor").textContent = active.filter(t => t.monitoring.state !== "covered").length;
  el("open-alerts").textContent = active.reduce((count, t) => count + t.open_alerts, 0);
  el("mode-hint").textContent = simulated
    ? "模拟记录单列，不进入实际视图；两种模式共用车辆池，演示建议使用独立数据库。"
    : "此次派车记为实际行程。演示请改用模拟视图和独立数据库。";
  options(el("op-vehicle"), [["", available.length ? "请选择车辆" : "没有可调度车辆"],
    ...available.map(v => [v.id, `${v.plate} · ${v.capacity_kg ?? "待核实"}${v.capacity_kg !== null ? " kg" : ""}`])]);
  for (const option of el("op-vehicle").options) {
    if (option.value && !dispatchable.some(v => String(v.id) === option.value)) option.disabled = true;
  }
  if (el("op-vehicle").selectedOptions[0]?.disabled) el("op-vehicle").value = "";
  el("op-dispatch").disabled = busy || !dispatchable.length;
  showBatchButtons();
  const queue = active.map(t => [t, ...pending(t)]).sort((a, b) => a[1] - b[1] || b[0].id - a[0].id);
  el("queue-empty").hidden = !!queue.length;
  el("shift-queue").replaceChildren(...queue.map(([t, weight, label]) => {
    const li = node("li");
    const button = node("button", `#${t.id} · ${t.vehicle_plate} · ${label}`, `queue-button ${weight < 2 ? "critical" : ""}`);
    button.type = "button";
    button.disabled = busy;
    button.addEventListener("click", () => { selectTrip(t.id); el("trip-select").focus(); });
    li.append(button);
    return li;
  }));
  const trip = visible.find(t => t.id === selected) ?? visible[0];
  if (selected !== (trip?.id ?? null)) { selected = trip?.id ?? null; resetTripInputs(); clearMaterial(); }
  el("trip-empty").hidden = !!trip;
  el("trip-content").hidden = !trip;
  if (!trip) return;
  options(el("trip-select"), visible.map(t => [t.id, `#${t.id} · ${t.vehicle_plate} · ${stages[t.stage]}`]), selected);
  renderTrip(trip);
}

async function reload() {
  const [v, t] = await Promise.all([api("/api/vehicles"), api("/api/trips")]);
  vehicles = v.vehicles;
  trips = t.trips;
}
function updateTrip(t) {
  const vehicle = vehicles.find(v => v.id === t.vehicle_id);
  if (vehicle) vehicle.status = t.status === "active" ? "in_transit" : "available";
  trips = [t, ...trips.filter(old => old.id !== t.id)];
  if (selected !== t.id) { resetTripInputs(); selected = t.id; }
}
async function run(action, message) {
  if (busy) return;
  busy = true;
  clearMaterial();
  const controls = forms.flatMap(id => [...el(id).elements]).concat(["trip-select", "work-mode", "op-assist", "op-refresh"].map(el));
  controls.forEach(c => { c.disabled = true; });
  render();
  try {
    await action();
    note(message);
  } catch (error) {
    note(error.message, true);
  } finally {
    busy = false;
    controls.forEach(c => { c.disabled = false; });
    render();
  }
}
function post(suffix, data) { return api(`/api/trips/${selected}/${suffix}`, data); }

el("add-batch").addEventListener("click", addBatch);
el("work-mode").addEventListener("change", () => selectTrip(null));
el("trip-select").addEventListener("change", e => selectTrip(Number(e.target.value)));
el("op-refresh").addEventListener("click", () => void run(reload, "台账已刷新，监测状态已重新计算。"));
el("dispatch-form").addEventListener("submit", event => {
  event.preventDefault();
  const data = {vehicle_id: Number(value("op-vehicle")), origin: value("op-origin"),
    destination: value("op-dest"), cargo: [...el("cargo-fields").children].map(payloadFrom),
    sample_minutes: Number(value("op-sample")), probe: value("op-probe"), simulated: value("work-mode") === "simulated"};
  void run(async () => {
    updateTrip(await api("/api/trips", data));
    event.target.reset();
    el("cargo-fields").replaceChildren();
    addBatch();
  }, "载重和温区校验通过，车辆已派出。");
});
el("reading-form").addEventListener("input", () => { readingDraft = null; });
el("reading-form").addEventListener("submit", event => {
  event.preventDefault();
  const t = getTrip();
  let data = readingDraft;
  if (!data) {
    const observed = value("op-observed");
    const dt = observed ? new Date(observed) : new Date();
    if (!Number.isFinite(dt.getTime())) { note("测量时间无效。", true); return; }
    data = {temp_c: value("op-temp"), note: value("op-reading-note"), observed_at: dt.toISOString(),
      source: t.simulated ? "replay" : "manual", event_key: value("op-key") || crypto.randomUUID()};
    readingDraft = data;
  }
  void run(async () => {
    updateTrip(await post("readings", data));
    readingDraft = null;
    event.target.reset();
  }, "读数已保存，温区判定和监测状态已更新。");
});
el("op-replay").addEventListener("click", () => {
  const t = getTrip();
  const index = samples.findIndex((_, i) => !t.readings.some(r => r.event_key === `scenario-${i + 1}`));
  if (index < 0) return;
  const [temp_c, comment] = samples[index];
  const data = {temp_c, note: comment, observed_at: new Date().toISOString(), source: "replay", event_key: `scenario-${index + 1}`};
  void run(async () => updateTrip(await post("readings", data)), `已回放模拟样例 ${index + 1}/${samples.length}。`);
});
el("review-form").addEventListener("submit", event => {
  event.preventDefault();
  const group = getTrip().incidents.find(g => g.id === Number(value("op-alert")));
  if (!group) return;
  const data = {operator: value("op-review-person"), note: value("op-review-note"),
    reading_ids: group.pending_reading_ids};
  void run(async () => {
    updateTrip(await post(`readings/${group.id}/review`, data));
    event.target.reset();
  }, "异常处置已追加，原始读数仍保留。");
});
el("stage-form").addEventListener("submit", event => {
  event.preventDefault();
  const action = getTrip().stage === "in_transit" ? "arrive" : "unload";
  const data = {operator: value("op-stage-person"), note: value("op-stage-note")};
  void run(async () => {
    updateTrip(await post(action, data));
    event.target.reset();
  }, action === "arrive" ? "已登记到货，请按实际情况确认卸货。" : "已登记卸货，请填写批次签收结果。");
});
el("receipt-form").addEventListener("submit", event => {
  event.preventDefault();
  const items = [...el("receipt-fields").children].map(group => ({batch_id: group.dataset.batch, ...payloadFrom(group)}));
  const data = {receiver: value("op-receiver"), items};
  void run(async () => {
    updateTrip(await post("finish", data));
    event.target.reset();
  }, "交接已归档，车辆恢复可调度。");
});
el("annotation-form").addEventListener("submit", event => {
  event.preventDefault();
  const [kind, id] = value("op-annotation-target").split(":");
  const data = {target_kind: kind, target_id: Number(id), operator: value("op-annotation-person"),
    note: value("op-annotation-note")};
  void run(async () => {
    updateTrip(await post("annotate", data));
    event.target.reset();
  }, "补注已追加，未修改原记录。");
});
el("op-assist").addEventListener("click", () => {
  void run(async () => {
    material = await api(`/api/trips/${selected}/assist`);
    el("assist-material").value = JSON.stringify(material, null, 2);
    el("assist-panel").hidden = false;
    el("assist-panel").open = true;
  }, "AI 交接材料已生成，未发送到外部模型。");
});
el("assist-export").addEventListener("click", () => {
  if (!material) return;
  const url = URL.createObjectURL(new Blob([el("assist-material").value], {type: "application/json"}));
  const link = node("a");
  link.href = url;
  link.download = `cold-chain-trip-${selected}-assist.json`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
addBatch();
void run(reload, "台账已就绪。先登记车辆，再按批次派车。");
