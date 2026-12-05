"use strict";

const byId = id => document.getElementById(id);
const form = byId("vehicle-form");
const types = {truck: "厢式冷藏车", van: "冷藏面包车", trailer: "冷藏半挂车", other: "其他"};
const states = {available: "可调度", in_transit: "运输中", maintenance: "维护中", inactive: "已停用"};
const timeFmt = new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short"});
let records = [];
let editing = null;
let lock = false;

const canonicalPlate = value => value.normalize("NFKC").replace(/[\s·・]/g, "").toUpperCase();

function showMessage(message, error = false) {
  byId("vehicle-notice").textContent = message;
  byId("vehicle-notice").classList.toggle("error", error);
}

async function api(path, options) {
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.message || "无法访问本机车辆台账。");
  return data;
}

function setEdit(record = null) {
  editing = record?.id ?? null;
  form.reset();
  byId("vehicle-form-title").textContent = record ? "编辑车辆" : "新增车辆";
  byId("save-vehicle").textContent = record ? "保存修改" : "登记车辆";
  byId("cancel-edit").hidden = !record;
  if (!record) return;
  byId("plate").value = record.plate;
  byId("vehicle-type").value = record.vehicle_type;
  byId("capacity").value = record.capacity_kg ?? "";
  byId("vehicle-status").value = record.status;
  byId("vehicle-note").value = record.note;
  byId("plate").focus();
}

function render() {
  const q = canonicalPlate(byId("vehicle-search").value);
  const status = byId("status-filter").value;
  const shown = records.filter(r => r.plate.includes(q) && (!status || r.status === status));
  byId("vehicle-count").textContent = records.length
    ? `显示 ${shown.length} / ${records.length} 辆`
    : "暂无车辆，请先登记。";
  const frag = document.createDocumentFragment();
  for (const r of shown) {
    const row = document.createElement("tr");
    row.insertCell().textContent = r.plate;
    row.insertCell().textContent = types[r.vehicle_type];
    row.insertCell().textContent = r.capacity_kg == null ? "—" : r.capacity_kg + " kg";
    const badge = row.insertCell();
    badge.textContent = states[r.status];
    badge.className = "vehicle-badge " + r.status;
    const stamp = row.insertCell();
    stamp.textContent = timeFmt.format(new Date(r.registered_at));
    stamp.title = r.registered_at;
    row.insertCell().textContent = r.note || "—";
    const button = document.createElement("button");
    button.textContent = "编辑";
    button.className = "secondary row-edit";
    button.setAttribute("aria-label", "编辑 " + r.plate);
    button.disabled = lock;
    button.addEventListener("click", () => { setEdit(r); showMessage(""); });
    row.insertCell().append(button);
    frag.append(row);
  }
  byId("vehicle-rows").replaceChildren(frag);
}

async function load() {
  records = (await api("/api/vehicles")).vehicles;
  render();
}

async function refresh() {
  try {
    await load();
  } catch (err) {
    byId("vehicle-count").textContent = "台账读取失败。";
    showMessage(err.message, true);
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (lock) return;
  const id = editing;
  const capacity = byId("capacity").value;
  const payload = {plate: byId("plate").value, vehicle_type: byId("vehicle-type").value,
    capacity_kg: capacity === "" ? null : Number(capacity), status: byId("vehicle-status").value,
    note: byId("vehicle-note").value};
  lock = true;
  const controls = [...form.elements, byId("reload-vehicles")];
  controls.forEach(el => { el.disabled = true; });
  render();
  try {
    const row = await api(id === null ? "/api/vehicles" : "/api/vehicles/" + id, {
      method: id === null ? "POST" : "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    // Update locally from the committed response so the save is not mistaken for a failed write if refresh fails.
    records = [row, ...records.filter(r => r.id !== row.id)].sort((a, b) => b.id - a.id);
    byId("vehicle-search").value = "";
    byId("status-filter").value = "";
    setEdit();
    showMessage((id === null ? "已登记：" : "已更新：") + row.plate);
  } catch (err) {
    showMessage(err.message, true);
  } finally {
    lock = false;
    controls.forEach(el => { el.disabled = false; });
    render();
  }
});
byId("cancel-edit").addEventListener("click", () => { setEdit(); showMessage(""); });
byId("vehicle-search").addEventListener("input", render);
byId("status-filter").addEventListener("change", render);
byId("reload-vehicles").addEventListener("click", () => void refresh());
void refresh();
