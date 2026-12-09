"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let lastEvent = 0;
  let changedReqBytes = new Set();
  let changedStsBytes = new Set();
  const flash = {};

  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString([], { hour12: false }) + "." + String(d.getMilliseconds()).padStart(3, "0");
  }

  function renderLevels(esp) {
    const box = $("levels");
    box.innerHTML = esp.levels.map((l) => {
      const segs = Array.from({ length: 10 }, (_, i) => `<div class="seg ${i < l.value ? "on" : ""}"></div>`).join("");
      const f = flash[l.id] && Date.now() - flash[l.id] < 2500 ? "flash" : "";
      return `<div class="level ${f}"><div class="level-head"><span>${esc(l.name)}</span><span>${l.value}/10</span></div><div class="segs">${segs}</div></div>`;
    }).join("");
    const st = $("esp-state");
    st.textContent = "ESP state: " + esp.state;
    st.className = "esp-state " + esp.state.split(" ")[0];
    $("applied-seq").textContent = esp.applied_seq;
    $("reject").textContent = esp.reject_reason === "None" ? "–" : `${esp.reject_reason} (seq ${esp.rejected_seq})`;
    $("veh-speed").textContent = esp.speed_kph == null ? "–" : `${esp.speed_kph.toFixed(1)} km/h`;
  }

  const sigToFunc = { BalanceLvlSts: "balance", BrkBalLvlSts: "brake_balance", StrRespLvlSts: "steering_response", TrcCtrlLvlSts: "traction_control", EspStabLvlSts: "esp_stabilization" };

  function bytesForSignals(map, names) {
    const out = new Set();
    map.forEach((sigs, i) => { if (sigs.some((s) => names.includes(s))) out.add(i); });
    return out;
  }

  function renderEvents(events, maps) {
    const list = $("events");
    for (const ev of events) {
      lastEvent = Math.max(lastEvent, ev.id);
      const changes = Object.entries(ev.changed || {}).map(([k, [a, b]]) => `<li>${esc(k)}: ${esc(a)} <span class="arrow">→</span> ${esc(b)}</li>`).join("");
      const lat = ev.latency_ms != null ? `<span class="lat">applied ${ev.latency_ms} ms after request</span>` : "";
      const li = document.createElement("li");
      li.className = ev.kind;
      li.innerHTML = `<div class="ev-head"><span class="badge">${esc(ev.frame)}</span><strong>${esc(ev.name)}</strong><span>${esc(ev.text)}</span>${lat}<span class="time">${fmtTime(ev.ts)}</span></div>` +
        (changes ? `<ul class="changes">${changes}</ul>` : "") + `<div class="data">data: ${esc(ev.data)}</div>`;
      list.prepend(li);
      const names = Object.keys(ev.changed || {});
      if (ev.kind === "request") changedReqBytes = bytesForSignals(maps["0x3A0"], names);
      if (ev.kind === "status") {
        changedStsBytes = bytesForSignals(maps["0x3A1"], names);
        names.forEach((n) => { if (sigToFunc[n]) flash[sigToFunc[n]] = Date.now(); });
      }
    }
    while (list.children.length > 150) list.removeChild(list.lastChild);
  }

  function renderAnatomy(el, row, map, changed) {
    if (!row) { el.innerHTML = '<span class="muted">no frame yet</span>'; return; }
    const bytes = row.data.split(" ");
    el.innerHTML = bytes.map((h, i) => {
      const bin = parseInt(h, 16).toString(2).padStart(8, "0");
      const sigs = (map[i] || []).join(", ") || "unused";
      return `<div class="byte ${changed.has(i) ? "changed" : ""}"><div class="idx">byte ${i}</div><div class="hex">${h}</div><div class="bits">${bin.slice(0, 4)} ${bin.slice(4)}</div><div class="sigs">${esc(sigs)}</div></div>`;
    }).join("");
  }

  function renderRows(rows) {
    $("rows").innerHTML = rows.map((r) => {
      const sigs = Object.entries(r.signals || {}).map(([k, v]) => `${esc(k)}=${esc(v)}`).join("  ");
      const e2e = r.crc_ok == null ? "–" : r.crc_ok ? '<span class="ok">CRC ok</span>' : '<span class="bad">CRC error</span>';
      return `<tr><td class="mono">${esc(r.id)}</td><td>${esc(r.name)}</td><td>${esc(r.direction)}</td><td>${r.dlc}</td><td class="mono">${esc(r.data)}</td><td>${r.cycle_ms ?? "–"} ms</td><td>${r.count}</td><td>${e2e}</td><td class="sigs">${sigs}</td></tr>`;
    }).join("");
  }

  async function poll() {
    try {
      const res = await fetch(`/api/snapshot?after=${lastEvent}`, { cache: "no-store" });
      if (!res.ok) throw new Error(res.status);
      const snap = await res.json();
      $("conn").textContent = "live";
      $("conn").className = "pill pill-on";
      renderEvents(snap.events, snap.byte_maps);
      if (snap.esp) renderLevels(snap.esp);
      renderRows(snap.rows);
      renderAnatomy($("anatomy"), snap.rows.find((r) => r.id === "0x3A0"), snap.byte_maps["0x3A0"], changedReqBytes);
      renderAnatomy($("anatomy-sts"), snap.rows.find((r) => r.id === "0x3A1"), snap.byte_maps["0x3A1"], changedStsBytes);
    } catch (e) {
      $("conn").textContent = "disconnected";
      $("conn").className = "pill pill-off";
    }
  }

  $("speed-set").addEventListener("click", async () => {
    const v = Number($("speed").value);
    if (!(v >= 0 && v <= 300)) return;
    await fetch("/api/sim", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ speed_kph: v }) });
  });
  fetch("/api/sim").then((r) => r.json()).then((s) => { $("speed").value = s.speed_kph ?? 0; }).catch(() => {});

  poll();
  setInterval(poll, 250);
})();
