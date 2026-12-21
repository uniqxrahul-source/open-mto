const state = {
  pendingFiles: [],
  steelRows: [],
  deckRows: [],
  abRows: [],
  workflowSteps: [],
  notes: [],
  computed: null,
  claudeAnalysis: null,
};

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function getAssumptions() {
  return {
    deck_thk_mm: Number(document.getElementById("inDeckThk").value || 0.75),
    deck_rib_factor: Number(document.getElementById("inDeckRib").value || 1.35),
    ab_embed_mm: Number(document.getElementById("inAbEmbed").value || 550),
    purlin_lap_m: Number(document.getElementById("inPurlinLap").value || 0),
    conn_plate_pct: Number(document.getElementById("inConnPct").value || 0),
  };
}

async function apiJson(url, payload = null) {
  const opts = payload !== null
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }
    : { method: "GET" };
  const res = await fetch(url, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: res.statusText }));
    throw new Error(err.error || res.statusText);
  }
  return res.json();
}

async function loadProfileDatalist() {
  try {
    const res = await apiJson("/api/profiles");
    const dl = document.getElementById("profileDatalist");
    dl.innerHTML = res.matches.map((p) => `<option value="${escapeHtml(p)}"></option>`).join("");
  } catch (e) {
    console.warn("Profile datalist load skipped:", e);
  }
}

const MAX_UPLOAD_BYTES = 500 * 1048576; // per file (server allows 2 GB per request)

function postWithProgress(url, formData, onProgress) {
  // XMLHttpRequest instead of fetch so large DXF/PDF uploads show % uploaded
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded, e.total);
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch (_e) {
        data = { error: `Server returned ${xhr.status}` };
      }
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, data });
    };
    xhr.onerror = () => reject(new Error("Upload failed - is the server running?"));
    xhr.send(formData);
  });
}

function renderPendingFiles() {
  const wrap = document.getElementById("droppedFilesWrap");
  if (!state.pendingFiles.length) {
    wrap.innerHTML = "";
    return;
  }
  wrap.innerHTML = state.pendingFiles
    .map((f, idx) => {
      const sz = f.size >= 1048576 ? `${(f.size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(f.size / 1024)).toLocaleString()} KB`;
      return `<span class="file-chip">${escapeHtml(f.name)} (${sz}) <button data-rm-file="${idx}" title="Remove">&times;</button></span>`;
    })
    .join("");
  wrap.querySelectorAll("button[data-rm-file]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      state.pendingFiles.splice(Number(ev.target.dataset.rmFile), 1);
      renderPendingFiles();
    });
  });
}

function addFiles(fileList) {
  for (const f of fileList) {
    const lower = f.name.toLowerCase();
    if (!lower.endsWith(".pdf") && !lower.endsWith(".dxf") && !lower.endsWith(".zip")) {
      alert(`Skipped '${f.name}': drop .dxf, .pdf or .zip (of drawings) files only.`);
      continue;
    }
    if (f.size > MAX_UPLOAD_BYTES) {
      alert(`Skipped '${f.name}': ${(f.size / 1048576).toFixed(0)} MB is over the ${MAX_UPLOAD_BYTES / 1048576} MB per-file limit.`);
      continue;
    }
    if (!state.pendingFiles.some((x) => x.name === f.name && x.size === f.size)) {
      state.pendingFiles.push(f);
    }
  }
  renderPendingFiles();
}

function renderWorkflowPanel(allNotes) {
  const card = document.getElementById("workflowCard");
  const show = state.workflowSteps.length || state.steelRows.length;
  card.style.display = show ? "block" : "none";
  if (!show) return;

  const wrap = document.getElementById("workflowStepsWrap");
  wrap.innerHTML = state.workflowSteps
    .map((w) => `<div class="wf-item"><div class="wf-title">&#10003; ${escapeHtml(w.step)}</div><div class="wf-detail">${escapeHtml(w.detail)}</div></div>`)
    .join("");

  const notesEl = document.getElementById("resultsNotes");
  notesEl.innerHTML = allNotes.length
    ? `<ul class="note-list">${allNotes.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul>`
    : "";
}

function renderDeckAndAbTables(data) {
  const sec = document.getElementById("deckAbSection");
  const hasDeck = state.deckRows.length > 0;
  const hasAb = state.abRows.length > 0;
  sec.style.display = hasDeck || hasAb ? "block" : "none";
  if (!hasDeck && !hasAb) return;

  const dMeta = data.deck || { total_area_sqm: 0, total_wt_kg: 0 };
  const aMeta = data.ab || { total_qty: 0, total_wt_kg: 0 };
  document.getElementById("deckAbMeta").textContent =
    `Net Decking: ${Number(dMeta.total_area_sqm || 0).toLocaleString()} m² (${Number(dMeta.total_wt_kg || 0).toLocaleString()} kg) • Anchor Bolts: ${Number(aMeta.total_qty || 0).toLocaleString()} pcs (${Number(aMeta.total_wt_kg || 0).toLocaleString()} kg)`;

  document.getElementById("deckWrap").style.display = hasDeck ? "block" : "none";
  if (hasDeck) {
    const dtb = document.getElementById("deckTbody");
    dtb.innerHTML = state.deckRows
      .map((r, i) => {
        const c = (dMeta.rows || [])[i] || {};
        return `<tr>
          <td class="num">${i + 1}</td>
          <td><input type="text" data-dk="${i}" data-f="drawing_ref" value="${escapeHtml(r.drawing_ref)}" /></td>
          <td><input type="text" data-dk="${i}" data-f="ref" value="${escapeHtml(r.ref)}" /></td>
          <td><input type="number" data-dk="${i}" data-f="thk_mm" step="0.05" value="${r.thk_mm ?? 0.75}" style="width:70px" /></td>
          <td><input type="number" data-dk="${i}" data-f="rib_factor" step="0.05" value="${r.rib_factor ?? 1.35}" style="width:65px" /></td>
          <td><input type="number" data-dk="${i}" data-f="area_sqm" step="0.01" value="${r.area_sqm ?? 0}" style="width:90px" /></td>
          <td class="num"><strong>${(c.total_wt ?? 0).toFixed(2)}</strong></td>
          <td><button class="btn small danger" data-del-dk="${i}">&times;</button></td>
        </tr>`;
      })
      .join("");
    dtb.querySelectorAll("input[data-dk]").forEach((inp) => {
      inp.addEventListener("change", (ev) => {
        const i = Number(ev.target.dataset.dk);
        const f = ev.target.dataset.f;
        state.deckRows[i][f] = ev.target.type === "number" ? Number(ev.target.value || 0) : ev.target.value;
        recomputeAndRenderResults();
      });
    });
    dtb.querySelectorAll("button[data-del-dk]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        state.deckRows.splice(Number(ev.target.dataset.delDk), 1);
        recomputeAndRenderResults();
      });
    });
  }

  document.getElementById("abWrap").style.display = hasAb ? "block" : "none";
  if (hasAb) {
    const atb = document.getElementById("abTbody");
    atb.innerHTML = state.abRows
      .map((r, i) => {
        const c = (aMeta.rows || [])[i] || {};
        return `<tr>
          <td class="num">${i + 1}</td>
          <td><input type="text" data-ab="${i}" data-f="drawing_ref" value="${escapeHtml(r.drawing_ref)}" /></td>
          <td><input type="text" data-ab="${i}" data-f="ref" value="${escapeHtml(r.ref)}" /></td>
          <td><input type="number" data-ab="${i}" data-f="dia_mm" step="1" value="${r.dia_mm ?? 20}" style="width:65px" /></td>
          <td><input type="number" data-ab="${i}" data-f="length_mm" step="10" value="${r.length_mm ?? 550}" style="width:75px" /></td>
          <td><input type="number" data-ab="${i}" data-f="nut_washer_kg" step="0.01" value="${r.nut_washer_kg ?? 0.22}" style="width:70px" /></td>
          <td><input type="number" data-ab="${i}" data-f="qty" step="1" value="${r.qty ?? 0}" style="width:70px" /></td>
          <td class="num"><strong>${(c.total_wt ?? 0).toFixed(2)}</strong></td>
          <td><button class="btn small danger" data-del-ab="${i}">&times;</button></td>
        </tr>`;
      })
      .join("");
    atb.querySelectorAll("input[data-ab]").forEach((inp) => {
      inp.addEventListener("change", (ev) => {
        const i = Number(ev.target.dataset.ab);
        const f = ev.target.dataset.f;
        state.abRows[i][f] = ev.target.type === "number" ? Number(ev.target.value || 0) : ev.target.value;
        recomputeAndRenderResults();
      });
    });
    atb.querySelectorAll("button[data-del-ab]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        state.abRows.splice(Number(ev.target.dataset.delAb), 1);
        recomputeAndRenderResults();
      });
    });
  }
}

async function recomputeAndRenderResults(notesOverride = null) {
  if (notesOverride !== null) state.notes = notesOverride;
  const assump = getAssumptions();
  const data = await apiJson("/api/validate", {
    steel_rows: state.steelRows,
    deck_rows: state.deckRows,
    ab_rows: state.abRows,
    conn_plate_pct: assump.conn_plate_pct,
  });
  state.computed = data;

  const sec = document.getElementById("resultsSection");
  sec.style.display = state.steelRows.length ? "block" : "none";
  const allNotes = [...(state.notes || []), ...(data.validation?.errors || []), ...(data.validation?.warnings || [])];
  renderWorkflowPanel(allNotes);
  renderDeckAndAbTables(data);
  if (!state.steelRows.length) return;

  const s = data.steel;
  document.getElementById("resultsMeta").textContent =
    `${s.rows.length} rows • Tot Length: ${s.total_length_m.toLocaleString()} m • S.Area: ${(s.total_sa_sqm || 0).toLocaleString()} m² • Grand Steel: ${s.grand_steel_kg.toLocaleString()} kg (${s.grand_steel_mt.toFixed(3)} MT)`;

  const tbody = document.getElementById("steelTbody");
  tbody.innerHTML = state.steelRows
    .map((r, idx) => {
      const c = s.rows[idx] || {};
      const bad = !c.resolved ? "class='row-unresolved'" : "";
      return `<tr ${bad}>
        <td class="num">${idx + 1}</td>
        <td><input type="text" data-idx="${idx}" data-field="drawing_ref" value="${escapeHtml(r.drawing_ref)}" /></td>
        <td><input type="text" data-idx="${idx}" data-field="member_mark" value="${escapeHtml(r.member_mark)}" /></td>
        <td><input type="text" data-idx="${idx}" data-field="profile" list="profileDatalist" value="${escapeHtml(r.profile)}" /></td>
        <td>${escapeHtml(c.category || "")}</td>
        <td><input type="text" data-idx="${idx}" data-field="grade" value="${escapeHtml(r.grade || "S355")}" style="width:60px" /></td>
        <td><input type="number" data-idx="${idx}" data-field="qty" step="1" value="${r.qty ?? 0}" style="width:62px" /></td>
        <td><input type="number" data-idx="${idx}" data-field="length_m" step="0.001" value="${r.length_m ?? 0}" style="width:76px" /></td>
        <td class="num">${(c.total_length_m ?? 0).toFixed(3)}</td>
        <td class="num">${(c.unit_wt ?? 0).toFixed(3)}</td>
        <td class="num"><strong>${(c.total_wt ?? 0).toFixed(2)}</strong></td>
        <td class="num">${(c.total_sa_sqm ?? 0).toFixed(2)}</td>
        <td><input type="text" data-idx="${idx}" data-field="remarks" value="${escapeHtml(r.remarks)}" /></td>
        <td><button class="btn small danger" data-del="${idx}">&times;</button></td>
      </tr>`;
    })
    .join("");

  tbody.querySelectorAll("input[data-idx]").forEach((inp) => {
    inp.addEventListener("change", (ev) => {
      const idx = Number(ev.target.dataset.idx);
      const field = ev.target.dataset.field;
      state.steelRows[idx][field] = ev.target.type === "number" ? Number(ev.target.value || 0) : ev.target.value;
      recomputeAndRenderResults();
    });
  });
  tbody.querySelectorAll("button[data-del]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      state.steelRows.splice(Number(ev.target.dataset.del), 1);
      recomputeAndRenderResults();
    });
  });
}

async function runTakeoffPipeline() {
  if (!state.pendingFiles.length) {
    alert("Please drop or select a .dxf or .pdf drawing file first.");
    return;
  }
  const prog = document.getElementById("takeoffProgress");
  prog.className = "status-bar";
  prog.style.display = "block";
  prog.textContent = `Running 7-step structural extraction on ${state.pendingFiles.length} file(s)...`;

  const assump = getAssumptions();
  try {
    const fd = new FormData();
    state.pendingFiles.forEach((f) => fd.append("files", f));
    fd.append("conn_plate_pct", String(assump.conn_plate_pct));
    fd.append("assumptions", JSON.stringify(assump));
    if (state.claudeAnalysis) {
      fd.append("claude_analysis", JSON.stringify(state.claudeAnalysis));
      fd.append("fill_from_claude", document.getElementById("chkFillFromClaude").checked ? "1" : "0");
    }
    const totalMb = state.pendingFiles.reduce((a, f) => a + f.size, 0) / 1048576;
    const { ok, data } = await postWithProgress("/api/auto-takeoff", fd, (done, total) => {
      const pct = Math.round((100 * done) / total);
      prog.textContent =
        pct < 100
          ? `Uploading ${state.pendingFiles.length} file(s), ${totalMb.toFixed(1)} MB... ${pct}%`
          : `Uploaded. Running 7-step structural extraction (large DXF files can take a minute)...`;
    });
    if (!ok) throw new Error(data.error || "Take-off failed");

    state.steelRows = data.steel_rows || [];
    state.deckRows = data.deck_rows || [];
    state.abRows = data.ab_rows || [];
    state.workflowSteps = data.workflow_steps || [];
    renderClaudeCompare(data.claude_compare || []);
    await recomputeAndRenderResults(data.notes || []);
    prog.textContent = state.steelRows.length
      ? `Done! Extracted ${state.steelRows.length} steel groups (${data.steel.grand_steel_kg.toLocaleString()} kg), ${state.deckRows.length} deck, ${state.abRows.length} AB groups.`
      : "Finished scanning, but no steel member tags were detected in the file.";
  } catch (err) {
    prog.className = "status-bar err";
    prog.textContent = `Error: ${err.message}`;
  }
}

async function exportSimpleExcel() {
  if (!state.steelRows.length) {
    alert("Run a Material Take-Off first.");
    return;
  }
  const assump = getAssumptions();
  const res = await fetch("/api/export-excel", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      project_title: "STRUCTURAL STEEL MATERIAL TAKE-OFF",
      drawing_ref: "",
      conn_plate_pct: assump.conn_plate_pct,
      steel_rows: state.steelRows,
      deck_rows: state.deckRows,
      ab_rows: state.abRows,
      force_export: true,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: "Excel export failed" }));
    alert(err.error || "Excel export failed");
    return;
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "Clean_Detailed_Steel_MTO.xlsx";
  a.click();
  URL.revokeObjectURL(url);
}

function bindEvents() {
  const dz = document.getElementById("dropZone");
  const fileInp = document.getElementById("dropFileInput");
  dz.addEventListener("click", () => fileInp.click());
  fileInp.addEventListener("change", (ev) => {
    addFiles(ev.target.files);
    fileInp.value = "";
  });
  dz.addEventListener("dragover", (ev) => {
    ev.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (ev) => {
    ev.preventDefault();
    dz.classList.remove("dragover");
    if (ev.dataTransfer?.files?.length) addFiles(ev.dataTransfer.files);
  });

  document.getElementById("btnClearDropped").addEventListener("click", () => {
    state.pendingFiles = [];
    state.steelRows = [];
    state.deckRows = [];
    state.abRows = [];
    state.workflowSteps = [];
    state.notes = [];
    state.claudeAnalysis = null;
    document.getElementById("claudeCard").style.display = "none";
    document.getElementById("claudeCompareCard").style.display = "none";
    renderPendingFiles();
    document.getElementById("takeoffProgress").style.display = "none";
    document.getElementById("workflowCard").style.display = "none";
    document.getElementById("resultsSection").style.display = "none";
    document.getElementById("deckAbSection").style.display = "none";
  });

  document.getElementById("btnStartTakeoff").addEventListener("click", runTakeoffPipeline);
  document.getElementById("btnReapplyAssump").addEventListener("click", () => {
    if (state.pendingFiles.length) runTakeoffPipeline();
    else recomputeAndRenderResults();
  });
  document.getElementById("btnAddSteelRow").addEventListener("click", () => {
    state.steelRows.push({
      drawing_ref: "MANUAL ENTRY",
      member_mark: "Beam",
      profile: "UB 305x165x46",
      grade: "S355",
      qty: 1,
      length_m: 6.0,
      remarks: "Added manually",
    });
    recomputeAndRenderResults();
  });
  document.getElementById("btnDownloadExcel").addEventListener("click", exportSimpleExcel);
}

bindEvents();
loadProfileDatalist();


// ---------------- Claude "Analyse Drawing" ----------------

function renderClaudeAnalysis(res) {
  const a = res.analysis;
  state.claudeAnalysis = a;
  const u = res.usage || {};
  document.getElementById("claudeMeta").textContent =
    `Model ${u.model || ""} - ${(u.input_tokens || 0).toLocaleString()} in / ${(u.output_tokens || 0).toLocaleString()} out tokens, about US$${u.est_cost_usd ?? "?"} - ${res.inputs?.images ?? 0} image(s) read`;
  document.getElementById("claudeBody").style.display = "block";
  document.getElementById("claudeSummary").textContent = a.project_summary || "";
  const q = a.questions || [];
  document.getElementById("claudeQuestions").innerHTML = q.length
    ? `<div class="status-bar err" style="display:block;"><strong>Claude asks you to confirm:</strong><ul class="note-list">${q.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul></div>`
    : "";
  document.getElementById("claudeFramesTbody").innerHTML = (a.frame_views || [])
    .map((f, i) => `<tr><td>${escapeHtml(f.title)}</td><td>${escapeHtml((f.grid_lines || []).join(", "))}</td>
      <td><input type="number" min="0" step="1" data-fv="${i}" value="${f.frame_count}" style="width:60px" /></td>
      <td>${f.span_m || ""}</td><td>${escapeHtml(f.notes)}</td></tr>`)
    .join("");
  document.getElementById("claudeMembersTbody").innerHTML = (a.members || [])
    .map((m, i) => `<tr>
      <td><input type="checkbox" data-cm="${i}" data-f="include" ${m.include === false ? "" : "checked"} /></td>
      <td>${escapeHtml(m.member_type)}</td>
      <td><input type="text" data-cm="${i}" data-f="profile" value="${escapeHtml(m.profile)}" list="profileDatalist" style="width:170px" /></td>
      <td><input type="number" data-cm="${i}" data-f="qty" min="0" step="1" value="${m.qty}" style="width:70px" /></td>
      <td><input type="number" data-cm="${i}" data-f="length_m" min="0" step="0.001" value="${m.length_m}" style="width:80px" /></td>
      <td>${escapeHtml(m.location)}</td><td>${escapeHtml(m.basis)}</td>
      <td class="conf-${escapeHtml(m.confidence)}">${escapeHtml(m.confidence)}</td></tr>`)
    .join("");
  document.getElementById("claudeNotes").innerHTML = (a.rules_and_notes || []).length
    ? `<h4 class="sub-hdr">Notes and assumptions</h4><ul class="note-list">${a.rules_and_notes.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>`
    : "";
  document.querySelectorAll("#claudeMembersTbody [data-cm]").forEach((el) => {
    el.addEventListener("change", (ev) => {
      const m = state.claudeAnalysis.members[Number(ev.target.dataset.cm)];
      const f = ev.target.dataset.f;
      m[f] = f === "include" ? ev.target.checked : (ev.target.type === "number" ? Number(ev.target.value || 0) : ev.target.value);
    });
  });
  document.querySelectorAll("#claudeFramesTbody [data-fv]").forEach((el) => {
    el.addEventListener("change", (ev) => {
      state.claudeAnalysis.frame_views[Number(ev.target.dataset.fv)].frame_count = Number(ev.target.value || 0);
    });
  });
}

function renderClaudeCompare(rows) {
  const card = document.getElementById("claudeCompareCard");
  if (!rows.length) {
    card.style.display = "none";
    return;
  }
  card.style.display = "block";
  const f = (v) => Number(v || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
  document.getElementById("claudeCompareTbody").innerHTML = rows
    .map((r) => `<tr class="cmp-${escapeHtml(r.status.replace(/\s+/g, "-"))}"><td>${escapeHtml(r.profile)}</td>
      <td>${f(r.engine_qty)}</td><td>${f(r.engine_kg)}</td><td>${f(r.claude_qty)}</td><td>${f(r.claude_kg)}</td>
      <td>${f(r.diff_kg)}</td><td>${escapeHtml(r.status)}</td></tr>`)
    .join("");
}

async function runClaudeAnalysis() {
  if (!state.pendingFiles.length) {
    alert("Please drop or select a .dxf or .pdf drawing file first.");
    return;
  }
  const card = document.getElementById("claudeCard");
  const prog = document.getElementById("claudeProgress");
  card.style.display = "block";
  prog.style.display = "block";
  prog.className = "status-bar";
  document.getElementById("claudeBody").style.display = "none";
  state.claudeAnalysis = null;
  const fd = new FormData();
  state.pendingFiles.forEach((f) => fd.append("files", f));
  fd.append("effort", "high");
  try {
    const { ok, data } = await postWithProgress("/api/analyse-drawing", fd, (done, total) => {
      prog.textContent = `Uploading for Claude analysis... ${Math.round((100 * done) / total)}%`;
    });
    if (!ok) throw new Error(data.error || "Analysis failed to start");
    const t0 = Date.now();
    for (;;) {
      await new Promise((r) => setTimeout(r, 2500));
      const st = await apiJson(`/api/analyse-drawing/${data.job_id}`);
      const secs = Math.round((Date.now() - t0) / 1000);
      if (st.status === "running") {
        prog.textContent = `${st.progress} (${secs}s - large sets can take a few minutes)`;
        continue;
      }
      if (st.status === "error") throw new Error(st.error || "Analysis failed");
      prog.textContent = `Claude analysis done in ${secs}s. Review below, then click Start Material Take-Off.`;
      renderClaudeAnalysis(st.result);
      break;
    }
  } catch (err) {
    prog.className = "status-bar err";
    prog.textContent = `Error: ${err.message}`;
  }
}

document.getElementById("btnAnalyse").addEventListener("click", runClaudeAnalysis);
