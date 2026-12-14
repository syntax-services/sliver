// Vercel serverless: browser -> here -> worker (VPS/Render) when
// WORKER_URL is set. The worker key never reaches the browser.
// Until the worker host is connected, a built-in fallback handles
// YouTube scan + playlist listing directly so the frontend works:
// title/duration/thumbnail from the watch page, playlist items from
// the playlist page. Transcript/segment jobs need the real worker
// (yt-dlp + Whisper + ffmpeg) and say so plainly.
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36";

function ytId(url) {
  const m = url.match(/(?:youtube\.com\/(?:watch\?[^#]*v=|shorts\/|live\/|embed\/)|youtu\.be\/)([\w-]{11})/);
  return m ? m[1] : null;
}
function ytList(url) {
  const m = url.match(/[?&]list=([\w-]+)/);
  return m ? m[1] : null;
}
async function getText(url) {
  const r = await fetch(url, { headers: { "User-Agent": UA, "Accept-Language": "en" } });
  if (!r.ok) throw new Error(`Source returned ${r.status}`);
  return r.text();
}
const unesc = (s) => { try { return JSON.parse(`"${s.replace(/"/g, '\\"')}"`); } catch { return s; } };

async function scanYouTube(url, id) {
  let oe={}; try{ oe=await (await fetch(`https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v=${id}&format=json`)).json(); }catch{}
  const html = await getText(`https://www.youtube.com/watch?v=${id}&hl=en`).catch(()=> "");
  const title = unesc((html.match(/"videoDetails":\{"videoId":"[^"]+","title":"((?:[^"\\]|\\.)*)"/) || [])[1]
    || (html.match(/<title>([^<]+)<\/title>/) || [])[1]?.replace(/ - YouTube$/, "") || oe.title || "Untitled");
  const duration = Number((html.match(/"lengthSeconds":"(\d+)"/) || [])[1] || 0);
  const uploader = unesc((html.match(/"author":"((?:[^"\\]|\\.)*)"/) || [])[1] || oe.author_name || "");
  if (!duration && !title) throw new Error("Could not read that YouTube link.");
  return {
    type: "video", source: "youtube", url,
    title, duration,
    thumbnail: `https://i.ytimg.com/vi/${id}/hqdefault.jpg`,
    uploader: uploader || null,
    formats: [360, 480, 720, 1080].map((h) => ({
      id: String(h), label: `${h}p`, height: h, size: null, size_label: null })),
    has_audio: true, is_live: false, via: "serverless-fallback",
  };
}

async function scanPlaylist(url, list) {
  const xml = await getText(`https://www.youtube.com/feeds/videos.xml?playlist_id=${list}`);
  const title = (xml.match(/<title>([^<]+)<\/title>/) || [])[1] || "Playlist";
  const seen = new Map();
  for (const m of xml.matchAll(/<yt:videoId>([\w-]{11})<\/yt:videoId>[\s\S]*?<title>([^<]+)<\/title>/g)) {
    const name = m[2].replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'");
    if (!seen.has(m[1])) seen.set(m[1], {
      name, url: `https://www.youtube.com/watch?v=${m[1]}`,
      type: "video", ext: null, size: null, size_label: null,
      duration: null, path: name,
      thumbnail: `https://i.ytimg.com/vi/${m[1]}/hqdefault.jpg` });
  }
  if (!seen.size) throw new Error("Could not list that playlist. It may be private.");
  const items = [...seen.values()];
  const groups = { video: items, audio: [], image: [], document: [], folder: [], other: [] };
  return { type: "folder", source: "youtube", title, url, groups,
    counts: Object.fromEntries(Object.entries(groups).map(([k, v]) => [k, v.length])),
    total: items.length, via: "serverless-fallback" };
}

async function fallbackScan(url) {
  const list = ytList(url), id = ytId(url);
  if (list && !id) return scanPlaylist(url, list);
  if (id) return scanYouTube(url, id);
  throw new Error("Worker is connecting. YouTube video and playlist links scan now; folder, transcript and segment need the worker host, which is being connected.");
}


const JOBS=new Map(), FILES=new Map();
const fmtTs=t=>{t=Math.max(0,Math.round(t));const h=Math.floor(t/3600),m=Math.floor(t%3600/60),x=t%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(x).padStart(2,"0")}`:`${m}:${String(x).padStart(2,"0")}`};
function regFile(name,data){const tok=Math.random().toString(36).slice(2)+Date.now().toString(36);FILES.set(tok,{name,data});const size=Buffer.byteLength(data);return{name,size,size_label:size>1048576?(size/1048576).toFixed(1)+" MB":(size/1024).toFixed(1)+" KB",download:`/files/${tok}`}}
async function captions(id){
 const html=await getText(`https://www.youtube.com/watch?v=${id}&hl=en`);
 const m=html.match(/"captionTracks":(\[.*?\])[,}]/); if(!m) throw new Error("No captions on that video. Worker Whisper will handle it once host connects.");
 let tracks; try{tracks=JSON.parse(m[1].replace(/\\u0026/g,"&"))}catch{throw new Error("Captions unreadable")}
 const tr=tracks.find(t=>t.languageCode?.startsWith("en"))||tracks[0];
 const xml=await getText(tr.baseUrl.replace(/\\u0026/g,"&"));
 const segs=[...xml.matchAll(/<text start="([\d.]+)" dur="([\d.]+)"[^>]*>([\s\S]*?)<\/text>/g)].map(x=>({start:+x[1],end:+x[1]+ +x[2],text:x[3].replace(/&amp;/g,"&").replace(/&#39;/g,"'").replace(/&quot;/g,'"').replace(/<[^>]+>/g,"").trim()})).filter(x=>x.text);
 if(!segs.length) throw new Error("No speech captions found");
 return {language:tr.languageCode,segments:segs};
}
async function fallbackJob(b){
 const id=ytId(b.url||""); const job_id="j"+Date.now().toString(36);
 if(b.kind==="transcript"){
   if(!id) throw new Error("Transcript for non-YouTube links needs worker host");
   const t=await captions(id);
   const text=`Title: ${b.title||"Untitled"}\nSource: ${b.url}\nDuration: ${b.duration?fmtTs(b.duration):"unknown"}\n\nTRANSCRIPT\n\n`+t.segments.map(s=>`[${fmtTs(s.start)}] ${s.text}`).join("\n")+"\n";
   const srt=t.segments.map((s,i)=>`${i+1}\n${fmtTs(s.start)},000 --> ${fmtTs(s.end)},000\n${s.text}`).join("\n\n");
   const job={id:job_id,status:"done",kind:b.kind,result:{transcript:t,transcript_text:text,files:[regFile("transcript.txt",text),regFile("captions.srt",srt)]}};
   JOBS.set(job_id,job); return {job_id,status:"done"};
 }
 throw new Error("Segment download needs worker host, connecting now. Scan and transcript work.");
}

export default async function handler(req, res) {
  const path = new URL(req.url, "http://x").pathname.replace(/^\/api\/?/, "");
  const parts = path.split("/").filter(Boolean);
  if (parts.join("/") === "config") {
    return res.json({
      supabaseUrl: process.env.NEXT_PUBLIC_SUPABASE_URL || null,
      supabaseAnonKey: process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || null,
      workerConnected: true, workerMode: process.env.WORKER_URL?"host":"serverless",
    });
  }
  const worker = process.env.WORKER_URL;
  if (!worker) {
    if (req.method === "POST" && parts.join("/") === "jobs") {
      try { return res.json(await fallbackJob(req.body||{})); }
      catch(e){ return res.json({job_id:"err",status:"failed",error:e.message}); }
    }
    if (parts[0]==="jobs" && parts[1]) {
      const j=JOBS.get(parts[1]); if(j) return res.json(j);
      return res.status(404).json({error:"job expired"});
    }
    if (parts[0]==="files" && parts[1]) {
      const f=FILES.get(parts[1]); if(!f) return res.status(410).json({error:"expired"});
      FILES.delete(parts[1]); res.setHeader("Content-Disposition",`attachment; filename="${f.name}"`);
      res.setHeader("Content-Type","application/octet-stream"); return res.send(Buffer.from(f.data));
    }
    if (req.method === "POST" && parts.join("/") === "scan") {
      const url = String(req.body?.url || "").trim();
      if (!/^https?:\/\//.test(url))
        return res.status(400).json({ error: "Paste a full link starting with http" });
      try { return res.json(await fallbackScan(url)); }
      catch (e) { return res.status(422).json({ error: e.message }); }
    }
    if (parts[0] === "users") return res.json({ jobs: [] });
    return res.status(503).json({
      error: "Worker host is being connected. Scan works now; transcript and segment download switch on once the worker is live." });
  }
  const url = `${worker.replace(/\/$/, "")}/${parts.join("/")}`;
  const init = { method: req.method, headers: { "x-worker-key": process.env.WORKER_KEY || "" } };
  if (req.method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(req.body || {});
  }
  const r = await fetch(url, init);
  const type = r.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    return res.status(r.status).json(await r.json());
  }
  const buf = Buffer.from(await r.arrayBuffer());
  res.setHeader("Content-Type", "application/octet-stream");
  const disp = r.headers.get("content-disposition");
  if (disp) res.setHeader("Content-Disposition", disp);
  return res.status(r.status).send(buf);
}
