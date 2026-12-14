const $ = (s) => document.querySelector(s);
const state = { scan: null, formatId: null, ranges: [],
                user: null, supabase: null, config: {} };

const guestId = () => {
  let id = localStorage.getItem("sliver_guest");
  if (!id) { id = "guest-" + Math.random().toString(36).slice(2, 12);
             localStorage.setItem("sliver_guest", id); }
  return id;
};
const userId = () => state.user?.id || guestId();
const fmtTime = (s) => {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60;
  const mm = h ? String(m).padStart(2, "0") : m;
  return `${h ? h + ":" : ""}${mm}:${String(sec).padStart(2, "0")}`;
};
/* Accept 83, 1:23, 01:02:03, 1m23s, 1.5m */
function parseTime(v) {
  if (v == null) return null;
  v = String(v).trim().toLowerCase();
  if (!v) return null;
  const hm = v.match(/^(?:(\d+)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?$/);
  if (hm && (hm[1] || hm[2] || hm[3]))
    return (+hm[1] || 0) * 3600 + (+hm[2] || 0) * 60 + (+hm[3] || 0);
  if (/^\d+(\.\d+)?$/.test(v)) return +v;
  const parts = v.split(":").map(Number);
  if (parts.some(isNaN) || parts.length > 3) return null;
  return parts.reduce((acc, p) => acc * 60 + p, 0);
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.supabase) {
    const { data } = await state.supabase.auth.getSession();
    if (data.session) headers.Authorization = `Bearer ${data.session.access_token}`;
  }
  const r = await fetch(path, { ...opts, headers });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || data.detail || `Error ${r.status}`);
  return data;
}

/* ------------------------------------------------------------ auth */
async function initAuth() {
  try { state.config = await (await fetch("/api/config")).json(); } catch {}
  const { supabaseUrl, supabaseAnonKey } = state.config;
  if (supabaseUrl && supabaseAnonKey && window.supabase) {
    state.supabase = window.supabase.createClient(supabaseUrl, supabaseAnonKey);
    const { data } = await state.supabase.auth.getUser();
    state.user = data.user;
    state.supabase.auth.onAuthStateChange((_e, session) => {
      state.user = session?.user || null; renderAuth(); loadQueue();
    });
  }
  renderAuth();
}
function renderAuth() {
  $("#authBtn").textContent = state.user ? state.user.email : "Sign in";
}
$("#authBtn").onclick = async () => {
  if (state.user) { await state.supabase.auth.signOut(); return; }
  if (!state.supabase) {
    $("#authMsg").textContent =
      "Accounts switch on once Supabase is connected. Guest queue works now.";
  }
  $("#authModal").classList.remove("hidden");
};
$("#authClose").onclick = () => $("#authModal").classList.add("hidden");
$("#googleBtn").onclick = async () => {
  if (!state.supabase) {
    $("#authMsg").textContent =
      "Google sign-in switches on once Supabase is connected. Guest queue works now.";
    return;
  }
  const { error } = await state.supabase.auth.signInWithOAuth({
    provider: "google",
    options: { redirectTo: location.origin },
  });
  if (error) $("#authMsg").textContent = error.message;
};
$("#authForm").onsubmit = async (e) => {
  e.preventDefault();
  if (!state.supabase) return;
  const { error } = await state.supabase.auth.signInWithOtp({
    email: $("#email").value,
    options: { emailRedirectTo: location.origin },
  });
  $("#authMsg").textContent = error ? error.message
    : "Check your email and tap the sign-in link.";
};

/* ------------------------------------------------------------ scan */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
            "'": "&#39;" }[c]));

async function scanUrl(url) {
  const data = await api("/api/scan", { method: "POST",
    body: JSON.stringify({ url }) });
  if (data.type === "folder") { renderFolder(data); return data; }
  state.scan = data;
  state.ranges = []; renderRanges();
  $("#transcriptOut").innerHTML = ""; $("#toolOut").innerHTML = "";
  renderScan();
  return data;
}

$("#scanForm").onsubmit = async (e) => {
  e.preventDefault();
  const btn = $("#scanBtn"); btn.disabled = true; btn.textContent = "Scanning…";
  $("#scanMsg").textContent = "";
  try { await scanUrl($("#url").value.trim()); }
  catch (err) { $("#scanMsg").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Scan link";
};

/* ------------------------------------------- folder links, sorted */
const GROUP_LABEL = { video: "Videos", audio: "Audio", image: "Images",
  document: "Documents", folder: "Folders", other: "Other files" };

function renderFolder(f) {
  state.folder = f;
  $("#folder").classList.remove("hidden");
  $("#folderTitle").textContent = f.title;
  const parts = Object.entries(f.counts).filter(([, n]) => n)
    .map(([g, n]) => `${n} ${GROUP_LABEL[g].toLowerCase()}`);
  $("#folderMeta").textContent =
    `${f.source} folder · ${f.total} items: ${parts.join(", ")}. ` +
    `Tap a video or audio to scan it.`;
  const box = $("#folderGroups");
  box.innerHTML = Object.entries(f.groups)
    .filter(([, items]) => items.length)
    .map(([g, items]) => `
      <h3 class="step-h">${GROUP_LABEL[g]} (${items.length})</h3>
      ${items.map((it) => {
        const meta = [it.size_label,
          it.duration ? fmtTime(it.duration) : null].filter(Boolean).join(" · ");
        const folder = it.path.includes("/")
          ? `<span class="muted">${esc(it.path.split("/").slice(0, -1).join(" / "))}</span><br>` : "";
        const action = (g === "video" || g === "audio")
          ? `<b>Scan →</b>` : `<b>Open ↓</b>`;
        return `<a class="dl folder-item" href="${esc(it.url)}"
          data-type="${g}" data-url="${esc(it.url)}">
          <span>${folder}${esc(it.name)}${meta ? `<br><span class="muted">${esc(meta)}</span>` : ""}</span>
          ${action}</a>`;
      }).join("")}`).join("");
  box.querySelectorAll(".folder-item").forEach((el) => {
    el.onclick = async (e) => {
      if (el.dataset.type !== "video" && el.dataset.type !== "audio") {
        el.target = "_blank"; el.rel = "noopener"; return;
      }
      e.preventDefault();
      $("#scanMsg").textContent = "Scanning that one…";
      try {
        await scanUrl(el.dataset.url);
        $("#scanMsg").textContent = "";
      } catch (err) { $("#scanMsg").textContent = err.message; }
    };
  });
  $("#folderSearch").value = "";
  $("#folder").scrollIntoView({ behavior: "smooth" });
}
$("#folderSearch").oninput = (e) => {
  const q = e.target.value.toLowerCase();
  document.querySelectorAll(".folder-item").forEach((el) =>
    el.style.display = el.textContent.toLowerCase().includes(q) ? "" : "none");
};

function renderScan() {
  const s = state.scan;
  $("#result").classList.remove("hidden");
  $("#thumb").src = s.thumbnail || "";
  $("#thumb").style.display = s.thumbnail ? "" : "none";
  $("#title").textContent = s.title;
  $("#meta").textContent =
    `${fmtTime(s.duration)} long${s.uploader ? " · " + s.uploader : ""}`;
  const q = $("#qualities"); q.innerHTML = "";
  const usable = s.formats.filter((f) => f.height <= 1080);
  const def = usable.find((f) => f.height === 480) || usable[0];
  if (!usable.some((f) => f.id === state.formatId)) state.formatId = def?.id || null;
  (usable.length ? usable : [{ id: null, label: "Best available" }]).forEach((f) => {
    const b = document.createElement("button");
    b.textContent = f.label + (f.size_label ? ` · ${f.size_label} full` : "");
    b.className = f.id === state.formatId ? "on" : "";
    b.onclick = () => { state.formatId = f.id; renderScan(); renderRanges(); };
    q.appendChild(b);
  });
  $("#result").scrollIntoView({ behavior: "smooth" });
}

/* ------------------------------------------------------------ jobs */
async function startJob(kind, extra = {}) {
  const job = await api("/api/jobs", { method: "POST", body: JSON.stringify({
    user_id: userId(), url: state.scan.url, kind,
    format_id: state.formatId,
    title: state.scan.title, duration: state.scan.duration, ...extra }) });
  loadQueue();
  return job;
}
async function pollJob(jobId, onDone, outEl) {
  for (let i = 0; i < 200; i++) {
    await new Promise((r) => setTimeout(r, 3000));
    const job = await api(`/api/jobs/${jobId}`).catch(() => null);
    if (!job || job.status === "queued" || job.status === "working") continue;
    loadQueue();
    if (job.status === "failed") {
      outEl.innerHTML = `<p class="msg">${job.error || "That failed, try again."}</p>`;
      return null;
    }
    onDone(job);
    return job;
  }
  outEl.innerHTML = `<p class="muted">Still working. Check your queue below in a bit.</p>`;
  return null;
}

/* ---------------------------------------------- step 1: transcript */
$("#transcriptBtn").onclick = async () => {
  const btn = $("#transcriptBtn");
  btn.disabled = true; btn.textContent = "Listening to the whole video…";
  $("#transcriptOut").innerHTML =
    `<p class="muted">Working… long videos take a few minutes. You can leave, it waits in your queue.</p>`;
  try {
    const { job_id } = await startJob("transcript");
    await pollJob(job_id, (job) => renderTranscript(job), $("#transcriptOut"));
  } catch (err) {
    $("#transcriptOut").innerHTML = `<p class="msg">${err.message}</p>`;
  }
  btn.disabled = false; btn.textContent = "Get transcript";
};

function renderTranscript(job) {
  const t = job.result?.transcript;
  if (!t?.segments?.length) {
    $("#transcriptOut").innerHTML = "<p class='muted'>No speech found in that video.</p>";
    return;
  }
  const files = job.result.files || [];
  const byExt = (ext) => files.find((f) => f.name.endsWith(ext));
  const dl = (f, label) => f
    ? `<a class="dl" href="/api${f.download}"><span>${label} · ${f.size_label}</span><b>Download ↓</b></a>` : "";
  $("#transcriptOut").innerHTML = `
    <button id="copyTranscript" class="big">Copy whole transcript</button>
    <p class="muted">Paste it into any AI and ask for the best clips with
       start and end times. Or download the file and send that instead.
       Each file deletes itself after download.</p>
    ${dl(byExt(".pdf"), "PDF document")}
    ${dl(byExt(".docx"), "Word document")}
    ${dl(byExt(".txt"), "Text file")}
    ${dl(byExt(".srt"), "Captions (.srt)")}
    <input id="tSearch" placeholder="Search the words… e.g. money" style="margin-top:14px">
    <p class="muted">Tap a line to put its time in the Start box below.</p>
    <div id="segs">${t.segments.map((s) =>
      `<div class="seg" data-start="${s.start}"><b>${fmtTime(s.start)}</b> ${s.text}</div>`).join("")}</div>`;
  $("#copyTranscript").onclick = async () => {
    const text = job.result.transcript_text ||
      t.segments.map((s) => `[${fmtTime(s.start)}] ${s.text}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      $("#copyTranscript").textContent = "Copied ✓ Now paste it to your AI";
    } catch {
      $("#copyTranscript").textContent = "Copy blocked, download the text file instead";
    }
  };
  $("#tSearch").oninput = (e) => {
    const q = e.target.value.toLowerCase();
    document.querySelectorAll(".seg").forEach((el) =>
      el.style.display = el.textContent.toLowerCase().includes(q) ? "" : "none");
  };
  $("#segs").onclick = (e) => {
    const seg = e.target.closest(".seg"); if (!seg) return;
    $("#rangeStart").value = fmtTime(+seg.dataset.start);
    $("#rangeEnd").focus();
    $("#rangeStart").scrollIntoView({ behavior: "smooth", block: "center" });
  };
}

/* ---------------------------------------------- step 2: segment */
function readRange() {
  const start = parseTime($("#rangeStart").value);
  const end = parseTime($("#rangeEnd").value);
  if (start == null || end == null)
    throw new Error("Type times like 12:30 and 13:05.");
  if (end <= start) throw new Error("End time must be after start time.");
  if (state.scan?.duration && start >= state.scan.duration)
    throw new Error(`That start is past the end of the video (${fmtTime(state.scan.duration)}).`);
  return { start, end: state.scan?.duration ? Math.min(end, state.scan.duration) : end };
}
function estMB(r) {
  const total = state.scan?.formats.find((f) => f.id === state.formatId)?.size;
  if (!total || !state.scan.duration) return "";
  return ` · ~${(total * (r.end - r.start) / state.scan.duration / 1048576).toFixed(1)} MB`;
}
function renderRanges() {
  const box = $("#rangeList");
  box.innerHTML = state.ranges.map((r, i) => `
    <div class="dl"><span>Range ${i + 1}: ${fmtTime(r.start)} → ${fmtTime(r.end)}${estMB(r)}</span>
    <button class="ghost small" data-del="${i}">Remove</button></div>`).join("");
  box.querySelectorAll("[data-del]").forEach((b) =>
    b.onclick = () => { state.ranges.splice(+b.dataset.del, 1); renderRanges(); });
  $("#segmentBtn").textContent = state.ranges.length > 1
    ? `Download ${state.ranges.length} segments` : "Download segment";
}
$("#addRangeBtn").onclick = () => {
  $("#rangeMsg").textContent = "";
  try {
    state.ranges.push(readRange());
    $("#rangeStart").value = ""; $("#rangeEnd").value = "";
    renderRanges();
  } catch (e) { $("#rangeMsg").textContent = e.message; }
};
$("#segmentBtn").onclick = async () => {
  $("#rangeMsg").textContent = "";
  let ranges = [...state.ranges];
  if ($("#rangeStart").value.trim() || $("#rangeEnd").value.trim()) {
    try { ranges.push(readRange()); }
    catch (e) { $("#rangeMsg").textContent = e.message; return; }
  }
  if (!ranges.length) {
    $("#rangeMsg").textContent = "Type a start and end time first, like 12:30 to 13:05.";
    return;
  }
  const btn = $("#segmentBtn");
  btn.disabled = true; btn.textContent = "Grabbing your segment…";
  try {
    await startJob("segment", { ranges });
    state.ranges = []; $("#rangeStart").value = ""; $("#rangeEnd").value = "";
    renderRanges();
    document.querySelector("#queue").scrollIntoView({ behavior: "smooth" });
  } catch (e) { $("#rangeMsg").textContent = e.message; }
  btn.disabled = false; renderRanges();
};

/* ------------------------------------------------------------ extras */
document.querySelector(".tools").onclick = async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const kind = b.dataset.tool;
  const extra = kind === "frame"
    ? { at: Math.max(0, parseTime(prompt("Grab frame at what time? e.g. 1:05", "0:05")) || 0) } : {};
  b.disabled = true;
  $("#toolOut").innerHTML = `<p class="muted">Working…</p>`;
  try {
    const { job_id } = await startJob(kind, extra);
    await pollJob(job_id, (job) => {
      if (kind === "silence") renderSilence(job.result.silences);
      else $("#toolOut").innerHTML =
        `<p class="muted">Done — download it from your queue below.</p>`;
    }, $("#toolOut"));
  } catch (err) { $("#toolOut").innerHTML = `<p class="msg">${err.message}</p>`; }
  b.disabled = false;
};
function renderSilence(silences) {
  $("#toolOut").innerHTML = silences?.length
    ? `<p class="muted">Dead space found. Clean moments usually start right after these:</p>` +
      silences.map((s) => `<div class="seg"><b>${fmtTime(s.start)}–${fmtTime(s.end)}</b>
        silent for ${s.length}s</div>`).join("")
    : "<p class='muted'>No long dead space found. Tight video.</p>";
}

/* ------------------------------------------------------------ queue */
async function loadQueue() {
  try {
    const { jobs } = await api(`/api/users/${encodeURIComponent(userId())}/jobs`);
    const box = $("#queue");
    if (!jobs.length) { box.innerHTML = "<p class='muted'>Nothing yet. Scan a link above.</p>"; return; }
    box.innerHTML = jobs.map((j) => `
      <div class="job">
        <span class="badge ${j.status}">${j.status}</span>
        <b>${{ segment: "Segment", audio: "Audio", frame: "Frame",
               silence: "Dead space", transcript: "Transcript" }[j.kind] || j.kind}</b>
        <span class="muted">${new Date(j.created * 1000).toLocaleTimeString()}</span>
        ${j.error ? `<p class="msg">${j.error}</p>` : ""}
        ${(j.result?.files || []).map((f) => `
          <a class="dl" href="/api${f.download}">
            <span>${f.name} · ${f.size_label}</span><b>Download ↓</b></a>`).join("")}
      </div>`).join("");
    if (jobs.some((j) => j.status === "queued" || j.status === "working"))
      setTimeout(loadQueue, 4000);
  } catch { /* worker offline: keep last view */ }
}
$("#refreshBtn").onclick = loadQueue;

initAuth().then(loadQueue);
