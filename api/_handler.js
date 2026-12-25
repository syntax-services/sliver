// Vercel serverless: browser -> here -> worker when WORKER_URL is set.
// Worker key never reaches browser. Without worker, stateless fallback:
// scan + captions transcript returned inline (no in-memory job polling,
// which broke across serverless instances), plain errors, no silent hangs.
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36";
const ytId=(url)=>{const m=String(url).match(/(?:youtube\.com\/(?:watch\?[^#]*v=|shorts\/|live\/|embed\/)|youtu\.be\/)([\w-]{11})/);return m?m[1]:null};
const ytList=(url)=>{const m=String(url).match(/[?&]list=([\w-]+)/);return m?m[1]:null};
async function getText(url){const r=await fetch(url,{headers:{"User-Agent":UA,"Accept-Language":"en",Cookie:"CONSENT=YES+cb"}});if(!r.ok)throw new Error(`Source returned ${r.status}`);return r.text()}
const unesc=(s)=>{try{return JSON.parse(`"${String(s).replace(/"/g,'\\"')}"`)}catch{return s}};
const decodeHtml=(s)=>String(s||"").replace(/&amp;/g,"&").replace(/&#39;|&apos;/g,"'").replace(/&quot;/g,'"').replace(/&lt;/g,"<").replace(/&gt;/g,">").replace(/<[^>]+>/g,"").trim();

async function innertube(id,client){
  const r=await fetch("https://www.youtube.com/youtubei/v1/player?prettyPrint=false",{method:"POST",headers:{"Content-Type":"application/json","User-Agent":UA},body:JSON.stringify({context:{client},videoId:id})});
  if(!r.ok)return null; return r.json().catch(()=>null);
}
const CLIENTS=[
 {clientName:"ANDROID_VR",clientVersion:"1.60.19",deviceMake:"Oculus",deviceModel:"Quest 3",osName:"Android",osVersion:"12L",hl:"en",gl:"US"},
 {clientName:"WEB",clientVersion:"2.20241201.00.00",hl:"en",gl:"US"},
 {clientName:"MWEB",clientVersion:"2.20241201.00.00",hl:"en",gl:"US"},
];
async function player(id){
  let best=null;
  for(const c of CLIENTS){const j=await innertube(id,c).catch(()=>null);if(!j)continue;
    if(j.playabilityStatus?.status==="OK"&&j.captions)return j;
    if(j.videoDetails?.lengthSeconds&&!best)best=j;
    if(j.captions&&!best?.captions)best=j;}
  return best;
}
async function scanYouTube(url,id){
  const [oe,p,html]=await Promise.all([
    fetch(`https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v=${id}&format=json`).then(r=>r.json()).catch(()=>({})),
    player(id).catch(()=>null),
    getText(`https://www.youtube.com/watch?v=${id}&hl=en`).catch(()=>"" )]);
  const vd=p?.videoDetails||{};
  const title=vd.title||unesc((html.match(/"videoDetails":\{"videoId":"[^"]+","title":"((?:[^"\\]|\\.)*)"/)||[])[1]||oe.title||"Untitled");
  const duration=Number(vd.lengthSeconds||(html.match(/"lengthSeconds":"(\d+)"/)||[])[1]||0);
  const uploader=vd.author||oe.author_name||"";
  const fmts=(p?.streamingData?.formats||[]).filter(f=>f.height).map(f=>({id:String(f.height),label:`${f.height}p`,height:f.height,size:Number(f.contentLength)||null,size_label:f.contentLength?(Number(f.contentLength)/1048576).toFixed(1)+" MB":null}));
  return {type:"video",source:"youtube",url,title,duration,thumbnail:`https://i.ytimg.com/vi/${id}/hqdefault.jpg`,uploader:uploader||null,
    formats:fmts.length?fmts:[360,480,720].map(h=>({id:String(h),label:`${h}p`,height:h,size:null,size_label:null})),
    has_audio:true,is_live:!!vd.isLiveContent,via:"serverless"};
}
async function scanPlaylist(url,list){
  const xml=await getText(`https://www.youtube.com/feeds/videos.xml?playlist_id=${list}`);
  const title=decodeHtml((xml.match(/<title>([^<]+)<\/title>/)||[])[1]||"Playlist");
  const seen=new Map();
  for(const m of xml.matchAll(/<yt:videoId>([\w-]{11})<\/yt:videoId>[\s\S]*?<title>([^<]+)<\/title>/g)){
    if(!seen.has(m[1]))seen.set(m[1],{name:decodeHtml(m[2]),url:`https://www.youtube.com/watch?v=${m[1]}`,type:"video",ext:null,size:null,size_label:null,duration:null,path:decodeHtml(m[2]),thumbnail:`https://i.ytimg.com/vi/${m[1]}/hqdefault.jpg`});}
  if(!seen.size)throw new Error("Could not list that playlist. It may be private.");
  const items=[...seen.values()];const groups={video:items,audio:[],image:[],document:[],folder:[],other:[]};
  return {type:"folder",source:"youtube",title,url,groups,counts:Object.fromEntries(Object.entries(groups).map(([k,v])=>[k,v.length])),total:items.length,via:"serverless"};
}
async function fallbackScan(url){const list=ytList(url),id=ytId(url);
  if(list&&!id)return scanPlaylist(url,list);
  if(id)return scanYouTube(url,id);
  throw new Error("That link needs the Sliver worker (folder and non-YouTube links). YouTube video and playlist links work here now.");}

const fmtTs=t=>{t=Math.max(0,Math.round(t));const h=Math.floor(t/3600),m=Math.floor(t%3600/60),x=t%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(x).padStart(2,"0")}`:`${m}:${String(x).padStart(2,"0")}`};
function parseCaptionXml(xml){
  let segs=[...xml.matchAll(/<p t="(\d+)" d="(\d+)"[^>]*>([\s\S]*?)<\/p>/g)].map(x=>({start:+x[1]/1000,end:(+x[1]+ +x[2])/1000,text:decodeHtml(x[3])})).filter(x=>x.text);
  if(!segs.length)segs=[...xml.matchAll(/<text start="([\d.]+)" dur="([\d.]+)"[^>]*>([\s\S]*?)<\/text>/g)].map(x=>({start:+x[1],end:+x[1]+ +x[2],text:decodeHtml(x[3])})).filter(x=>x.text);
  return segs;
}
async function captions(id){
  const p=await player(id).catch(()=>null);
  let tracks=p?.captions?.playerCaptionsTracklistRenderer?.captionTracks||[];
  if(!tracks.length){
    const html=await getText(`https://www.youtube.com/watch?v=${id}&hl=en`).catch(()=>"" );
    const m=html.match(/"captionTracks":(\[.*?\])[,}]/);
    if(m){try{tracks=JSON.parse(m[1])}catch{}}
  }
  if(!tracks.length)throw new Error("No captions found for that video from here. Try another link, or the worker Whisper transcript once the worker host is connected.");
  const tr=tracks.find(t=>t.languageCode?.startsWith("en"))||tracks[0];
  let capUrl=tr.baseUrl.replace(/\\u0026/g,"&");
  // Chinese/Korean drama links often carry only native subtitles.
  // YouTube can serve those same public captions translated to
  // English (tlang), which beats a 45-minute Whisper run on the VPS.
  const langs=p?.captions?.playerCaptionsTracklistRenderer?.translationLanguages||[];
  if(!tr.languageCode?.startsWith("en")&&langs.some(l=>l.languageCode==="en"))capUrl+=(capUrl.includes("?")?"&":"?")+"tlang=en";
  const xml=await getText(capUrl);
  const segs=parseCaptionXml(xml);
  if(!segs.length)throw new Error("Captions were empty for that video.");
  return {language:tr.languageCode,segments:segs};
}
async function fallbackJob(b){
  const id=ytId(b.url||"");const job_id="j"+Date.now().toString(36);
  if(b.kind==="transcript"){
    if(!id)throw new Error("Transcript for non-YouTube links needs the Sliver worker host.");
    const t=await captions(id);
    const text=`Title: ${b.title||"Untitled"}\nSource: ${b.url}\nDuration: ${b.duration?fmtTs(b.duration):"unknown"}\n\nSend this transcript to any AI and ask for the best clips with start and end times.\n\nTRANSCRIPT\n\n`+t.segments.map(s=>`[${fmtTs(s.start)}] ${s.text}`).join("\n")+"\n";
    const srt=t.segments.map((s,i)=>`${i+1}\n${fmtTs(s.start)},000 --> ${fmtTs(s.end)},000\n${s.text}`).join("\n\n");
    // Inline result: no server memory, survives serverless instance hops.
    return {job_id,status:"done",job:{id:job_id,status:"done",kind:b.kind,created:Math.floor(Date.now()/1000),result:{transcript:t,transcript_text:text,files:[{name:"transcript.txt",size:text.length,size_label:(text.length/1024).toFixed(1)+" KB",content:text},{name:"captions.srt",size:srt.length,size_label:(srt.length/1024).toFixed(1)+" KB",content:srt}]}}};
  }
  if(b.kind==="segment")throw new Error("Segment download needs the Sliver worker host (yt-dlp + ffmpeg), which is being connected. Your ranges were kept, nothing was downloaded.");
  throw new Error("That tool needs the Sliver worker host, which is being connected.");
}

export default async function handler(req,res){
  const path=new URL(req.url,"http://x").pathname.replace(/^\/api\/?/,"");
  const parts=path.split("/").filter(Boolean);
  if(parts.join("/")==="config")return res.json({supabaseUrl:process.env.NEXT_PUBLIC_SUPABASE_URL||null,supabaseAnonKey:process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY||null,authConfigured:!!(process.env.NEXT_PUBLIC_SUPABASE_URL&&process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY),workerConnected:!!process.env.WORKER_URL,workerMode:process.env.WORKER_URL?"host":"serverless"});
  if(parts.join("/")==="health"){
    let workerHealth=null;
    if(process.env.WORKER_URL){try{const r=await fetch(process.env.WORKER_URL.replace(/\/$/,"")+"/health",{signal:AbortSignal.timeout(8000)});if(r.ok)workerHealth=await r.json()}catch{}}
    return res.json({ok:true,mode:process.env.WORKER_URL?"host":"serverless",authConfigured:!!process.env.NEXT_PUBLIC_SUPABASE_URL,worker:workerHealth});}
  const worker=process.env.WORKER_URL;
  if(!worker){
    if(req.method==="POST"&&parts.join("/")==="jobs"){
      try{return res.json(await fallbackJob(req.body||{}))}
      catch(e){return res.status(422).json({status:"failed",error:e.message})}
    }
    if(parts[0]==="jobs")return res.status(404).json({error:"That job is not stored on the server. Transcripts return straight away and wait in your queue on this phone."});
    if(req.method==="POST"&&parts.join("/")==="scan"){
      const url=String(req.body?.url||"").trim();
      if(!/^https?:\/\//.test(url))return res.status(400).json({error:"Paste a full link starting with http"});
      try{return res.json(await fallbackScan(url))}catch(e){return res.status(422).json({error:e.message})}
    }
    if(parts[0]==="users")return res.json({jobs:[]});
    return res.status(503).json({error:"Worker host is being connected. Scan and YouTube transcript work now."});
  }
  // Transcript: public captions first. This avoids a media download
  // (and YouTube datacenter bot checks on the worker) entirely. Only
  // videos with no captions fall through to worker Whisper below.
  if(req.method==="POST"&&parts.join("/")==="jobs"&&req.body?.kind==="transcript"&&ytId(req.body?.url||"")){
    try{return res.json(await fallbackJob(req.body||{}))}catch(e){/* no captions: worker Whisper */}
  }
  // YouTube scan is fast serverless; worker yt-dlp scan can exceed the
  // 60s function limit on the small VPS. Worker still does jobs/segments
  // and every non-YouTube or folder link.
  if(req.method==="POST"&&parts.join("/")==="scan"){
    const scanUrl=String(req.body?.url||"").trim();
    if(ytId(scanUrl)||ytList(scanUrl)){
      try{const out=await fallbackScan(scanUrl);
        // Untitled + duration 0 means YouTube refused the server
        // (region/private/removed). Do not fake a working scan with
        // made-up formats; let the worker try, then say so plainly.
        if(out.type!=="video"||(out.title&&out.title!=="Untitled")||out.duration)return res.json(out);
      }catch(e){/* fall through to worker */}
    }
  }
  const url=`${worker.replace(/\/$/,"")}/${parts.join("/")}`;
  const init={method:req.method,headers:{"x-worker-key":process.env.WORKER_KEY||""}};
  if(req.method!=="GET"){init.headers["Content-Type"]="application/json";init.body=JSON.stringify(req.body||{})}
  try{
    const r=await fetch(url,{...init,signal:AbortSignal.timeout(parts[0]==="scan"?50000:25000)});
    const type=r.headers.get("content-type")||"";
    if(type.includes("application/json")){const data=await r.json();
      if(!r.ok&&parts[0]==="scan"&&/unavailable|private/i.test(data.detail||data.error||""))
        return res.status(422).json({error:"That video is unavailable from Sliver's server. It may be private, removed, or blocked in the server's country even though it plays on your phone. Try another link, or paste a Drive or Dropbox link."});
      return res.status(r.status).json(data);}
    const buf=Buffer.from(await r.arrayBuffer());
    res.setHeader("Content-Type","application/octet-stream");
    const disp=r.headers.get("content-disposition");if(disp)res.setHeader("Content-Disposition",disp);
    return res.status(r.status).send(buf);
  }catch(e){
    if(req.method==="POST"&&parts.join("/")==="jobs"&&req.body?.kind==="transcript"&&ytId(req.body?.url||"")){
      try{return res.json(await fallbackJob(req.body||{}))}catch(e2){return res.status(422).json({status:"failed",error:e2.message})}
    }
    return res.status(502).json({error:"Sliver worker did not answer. Try again in a minute."})}
}
