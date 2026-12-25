"""
Sliver worker — runs on our own server (VPS), never on Supabase storage.
Sliver does NOT cut clips. It is a grabber for long, very large files,
in two scans:
  1. Transcript scan — local Whisper (tiny model, free) turns the whole
     video into timestamped text the user can copy, or download as PDF /
     document / text, and send to any AI to ask for the best parts.
  2. Download scan — user types a start and end timestamp and downloads
     ONLY that segment (a few MB), then cuts properly in CapCut.
Plus small extras: audio-only MP3, frame grab, silence/dead-space finder.

Media lives only in DATA_DIR/<user_id>/<job_id>/ behind unguessable
download tokens. Files auto-delete: after download, or when TTL expires,
whichever comes first. Metadata/queue persist in SQLite here and are
mirrored to Supabase by the frontend when configured.
"""
import gc, hashlib, hmac, json, os, re, secrets, shutil, sqlite3, subprocess
import queue as queue_mod
import textwrap, threading, time, uuid, zipfile
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import folders as folder_links

DATA_DIR = Path(os.environ.get("SLIVER_DATA", Path(__file__).parent / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
WORKER_KEY = os.environ.get("WORKER_KEY", "dev-key-change-me")
TTL_SECONDS = int(os.environ.get("SLIVER_TTL", 6 * 3600))          # 6h default
MAX_DURATION = int(os.environ.get("SLIVER_MAX_DURATION", 4 * 3600))
# Multilingual base, not base.en: students paste Chinese/Korean drama
# links too, and an English-only model turns those into garbage.
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base")
# Transcribe in short chunks. Feeding a whole 45-minute episode to
# faster-whisper with VAD on made ONNX Runtime die with
# "Pow node ... bad allocation" on the 2 GB VPS (Dec 25, student link).
WHISPER_CHUNK_SECONDS = max(60, int(os.environ.get("SLIVER_WHISPER_CHUNK", "300")))
WHISPER_THREADS = max(1, int(os.environ.get("SLIVER_WHISPER_THREADS", "1")))
# Job queue: VPS is small (t3.small, 2 vCPU / 2 GB). One heavy job at a
# time by default; everyone else waits in line instead of crashing it.
CONCURRENCY = max(1, int(os.environ.get("SLIVER_CONCURRENCY", "1")))
MAX_QUEUE = int(os.environ.get("SLIVER_MAX_QUEUE", "50"))
MAX_PER_USER = int(os.environ.get("SLIVER_MAX_PER_USER", "3"))
MIN_FREE_GB = float(os.environ.get("SLIVER_MIN_FREE_GB", "5"))
DB = DATA_DIR / "sliver.db"

app = FastAPI(title="Sliver worker")
_lock = threading.Lock()
_whisper = None
_whisper_lock = threading.Lock()
_job_queue = queue_mod.Queue()


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, user_id TEXT, url TEXT, title TEXT, kind TEXT,
        status TEXT, error TEXT, created REAL, expires REAL, result TEXT)""")
    cols = [r[1] for r in c.execute("PRAGMA table_info(jobs)")]
    if "payload" not in cols:
        c.execute("ALTER TABLE jobs ADD COLUMN payload TEXT")
    c.execute("""CREATE TABLE IF NOT EXISTS files(
        token TEXT PRIMARY KEY, job_id TEXT, user_id TEXT, path TEXT,
        name TEXT, size INTEGER, expires REAL, downloaded INTEGER DEFAULT 0)""")
    return c


def check_key(key):
    if not hmac.compare_digest(key or "", WORKER_KEY):
        raise HTTPException(401, "bad worker key")


YTDLP = shutil.which("yt-dlp") or str(Path(__import__("sys").executable).parent / "yt-dlp")
# YouTube needs a JS runtime for full format lists; node or deno both work.
JS_RUNTIME = shutil.which("node") or shutil.which("deno")
YTDLP_ARGS = ["--js-runtimes", f"{'node' if shutil.which('node') else 'deno'}:{JS_RUNTIME}"] if JS_RUNTIME else []
# Only for dev machines behind a TLS-intercepting proxy. Never set on the VPS.
if os.environ.get("SLIVER_INSECURE_TLS") == "1":
    YTDLP_ARGS.append("--no-check-certificates")


BOT_BLOCK = ("sign in to confirm", "not a bot", "confirm you are not a bot",
             "login required", "requires authentication")

def is_bot_block(msg):
    m = str(msg).lower()
    return any(x in m for x in BOT_BLOCK)

def run(cmd, timeout=1800):
    if cmd[0] == "yt-dlp":
        # Optional: owner's own cookies file placed on the VPS by hand
        # (SLIVER_YT_COOKIES=C:\\sliver\\yt-cookies.txt). Never collected
        # in chat, never another person's account.
        extra = []
        cookies = os.environ.get("SLIVER_YT_COOKIES", "")
        if cookies and Path(cookies).exists():
            extra += ["--cookies", cookies]
        cmd = [YTDLP] + YTDLP_ARGS + extra + ["--sleep-requests", "1"] + cmd[1:]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        err = (p.stderr or p.stdout)[-800:]
        if is_bot_block(err):
            raise RuntimeError(
                "YouTube is bot-checking this server for that video, so "
                "Sliver cannot download it from here. Transcript still "
                "works from captions. For a segment, upload the file or "
                "paste a direct/Drive/Dropbox link instead.")
        raise RuntimeError(err)
    return p.stdout


def ytdlp_json(url):
    out = run(["yt-dlp", "--no-playlist", "--dump-single-json",
               "--no-warnings", url], timeout=120)
    return json.loads(out)


def fmt_size(n):
    if not n:
        return None
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


# ---------------------------------------------------------------- scan
class ScanIn(BaseModel):
    url: str


@app.get("/health")
def health():
    free_gb = shutil.disk_usage(DATA_DIR).free / 1e9
    with db() as c:
        counts = dict(c.execute(
            "SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
    return {"ok": True, "service": "sliver-worker",
            "ttl_hours": TTL_SECONDS / 3600, "model": WHISPER_MODEL,
            "workers": CONCURRENCY, "queue_depth": _job_queue.qsize(),
            "whisper_chunk_seconds": WHISPER_CHUNK_SECONDS, "vad": "per-chunk",
            "jobs": counts, "disk_free_gb": round(free_gb, 1)}


@app.post("/scan")
def scan(body: ScanIn, x_worker_key: str = Header(None)):
    check_key(x_worker_key)
    url = body.url.strip()
    if not re.match(r"https?://", url):
        raise HTTPException(400, "Paste a full link starting with http")
    source, kind = folder_links.detect(url)
    # Folder / playlist links: sort everything inside, grouped by type.
    # The user then taps one video and scans that single link as normal.
    if kind in ("folder", "playlist"):
        try:
            return folder_links.list_folder(url, run)
        except Exception as e:
            raise HTTPException(422, f"Could not list that folder. {str(e)[:250]}")
    if source == "dropbox" and kind == "file":
        url = folder_links.dropbox_raw(url)
    try:
        info = ytdlp_json(url)
    except Exception as e:
        # Unknown page that is not a single video: maybe it is a folder
        # page full of asset links (campaign clip banks and the like).
        if kind == "page":
            try:
                return folder_links.list_folder(url, run)
            except Exception:
                pass
        raise HTTPException(422, f"Could not read that link. {str(e)[:200]}")
    duration = info.get("duration") or 0
    if not duration and source in ("direct", "dropbox", "drive"):
        try:  # direct files: yt-dlp often reports no duration, probe it
            duration = float(run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "csv=p=0", url], timeout=60).strip() or 0)
        except Exception:
            duration = 0
    if duration > MAX_DURATION:
        raise HTTPException(422, "That video is too long for Sliver (4h max).")
    formats = []
    seen = set()
    for f in info.get("formats") or []:
        h = f.get("height")
        if not h or f.get("vcodec") in (None, "none"):
            continue
        label = f"{h}p"
        if label in seen:
            continue
        seen.add(label)
        size = f.get("filesize") or f.get("filesize_approx")
        formats.append({"id": f["format_id"], "label": label, "height": h,
                        "size": size, "size_label": fmt_size(size)})
    formats.sort(key=lambda x: x["height"])
    audio = [f for f in (info.get("formats") or [])
             if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
    return {
        "type": "video", "source": source,
        "url": url, "title": info.get("title") or "Untitled",
        "duration": duration, "thumbnail": info.get("thumbnail"),
        "uploader": info.get("uploader"), "formats": formats,
        "has_audio": bool(audio) or bool(formats),
        "is_live": bool(info.get("is_live")),
    }


# ---------------------------------------------------------------- jobs
class JobIn(BaseModel):
    user_id: str = "guest"
    url: str
    kind: str = "transcript"        # transcript | segment | audio | frame | silence
    format_id: str | None = None    # quality for segment download
    ranges: list[dict] = []         # [{start, end}] seconds, typed by user
    at: float = 0                   # frame timestamp
    title: str | None = None        # from scan, for transcript export header
    duration: float | None = None   # from scan, seconds


def job_dir(user_id, job_id):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", user_id)[:64] or "guest"
    d = DATA_DIR / safe / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def register_file(job_id, user_id, path: Path, name):
    token = secrets.token_urlsafe(24)
    with _lock, db() as c:
        c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,0)",
                  (token, job_id, user_id, str(path), name,
                   path.stat().st_size, time.time() + TTL_SECONDS))
    return {"name": name, "size": path.stat().st_size,
            "size_label": fmt_size(path.stat().st_size),
            "download": f"/files/{token}", "expires_in_hours": TTL_SECONDS / 3600}


def download_source(url, fmt, dest: Path, audio_only=False):
    if audio_only:
        sel = "bestaudio/best"
    elif fmt:
        sel = f"{fmt}+bestaudio/bv*[height<=720]+ba/b[height<=720]/b"
    else:
        sel = "bv*[height<=720]+ba/b[height<=720]/b"
    run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", sel,
         "--merge-output-format", "mp4", "-o", str(dest), url])
    # yt-dlp may append/change extension
    if not dest.exists():
        cands = sorted(dest.parent.glob(dest.stem + ".*"))
        if not cands:
            raise RuntimeError("download produced no file")
        cands[0].rename(dest)
    return dest


def probe_duration(path):
    out = run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
               "-of", "csv=p=0", str(path)], timeout=60)
    return float(out.strip() or 0)


def do_job(job_id, body: JobIn):
    with _lock, db() as c:
        c.execute("UPDATE jobs SET status='working' WHERE id=?", (job_id,))
    d = job_dir(body.user_id, job_id)
    result = {}
    try:
        src = d / "source.mp4"
        if body.kind == "audio":
            raw = download_source(body.url, None, d / "source_audio", audio_only=True)
            out = d / "audio.mp3"
            run(["ffmpeg", "-y", "-i", str(raw), "-vn", "-b:a", "128k", str(out)])
            raw.unlink(missing_ok=True)
            result["files"] = [register_file(job_id, body.user_id, out, "audio.mp3")]
        elif body.kind == "frame":
            download_source(body.url, body.format_id, src)
            out = d / "frame.jpg"
            run(["ffmpeg", "-y", "-ss", str(body.at), "-i", str(src),
                 "-frames:v", "1", "-q:v", "2", str(out)])
            src.unlink(missing_ok=True)
            result["files"] = [register_file(job_id, body.user_id, out, "frame.jpg")]
        elif body.kind in ("silence", "transcript"):
            raw = download_source(body.url, None, d / "source_audio", audio_only=True)
            wav = d / "audio.wav"
            run(["ffmpeg", "-y", "-i", str(raw), "-vn", "-ar", "16000", "-ac", "1", str(wav)])
            raw.unlink(missing_ok=True)
            if body.kind == "silence":
                result["silences"] = detect_silence(wav)
            else:  # transcript scan — the main product
                result["transcript"] = transcribe(wav)
                title, duration = body.title, body.duration
                if not title or not duration:
                    try:
                        info = ytdlp_json(body.url)
                        title = title or info.get("title")
                        duration = duration or info.get("duration")
                    except Exception:
                        pass
                text = transcript_text(title, body.url, duration,
                                       result["transcript"])
                result["transcript_text"] = text
                slug = re.sub(r"[^A-Za-z0-9]+", "-", title or "transcript").strip("-")[:40] or "transcript"
                files = []
                txt = d / "transcript.txt"; txt.write_text(text, encoding="utf-8")
                files.append(register_file(job_id, body.user_id, txt, f"{slug}-transcript.txt"))
                pdf = d / "transcript.pdf"; pdf.write_bytes(make_pdf(text))
                files.append(register_file(job_id, body.user_id, pdf, f"{slug}-transcript.pdf"))
                docx = d / "transcript.docx"; make_docx(text, docx)
                files.append(register_file(job_id, body.user_id, docx, f"{slug}-transcript.docx"))
                srt = d / "captions.srt"
                srt.write_text(to_srt(result["transcript"]))
                files.append(register_file(job_id, body.user_id, srt, f"{slug}-captions.srt"))
                result["files"] = files
            wav.unlink(missing_ok=True)
        elif body.kind == "segment":  # download scan: only the typed range(s)
            ranges = clean_ranges(body.ranges, body.duration)
            if not ranges:
                raise RuntimeError("Type a start and end time first, e.g. 12:30 to 13:05")
            files = []
            for i, (start, end) in enumerate(ranges, 1):
                out = d / f"segment_{i:02d}.mp4"
                download_segment(body.url, body.format_id, start, end, out, d)
                files.append(register_file(
                    job_id, body.user_id, out,
                    f"segment-{i:02d}-{fmt_ts(start).replace(':', '')}-{fmt_ts(end).replace(':', '')}.mp4"))
            result["files"] = files
            result["ranges"] = [{"start": s, "end": e} for s, e in ranges]
        else:
            raise RuntimeError(f"Unknown job kind: {body.kind}")
        status, error = "done", None
    except Exception as e:
        status, error = "failed", plain_error(e)
        shutil.rmtree(d, ignore_errors=True)
    with _lock, db() as c:
        c.execute("UPDATE jobs SET status=?, error=?, result=? WHERE id=?",
                  (status, error, json.dumps(result), job_id))


def detect_silence(wav: Path):
    p = subprocess.run(
        ["ffmpeg", "-i", str(wav), "-af", "silencedetect=noise=-35dB:d=0.8",
         "-f", "null", "-"], capture_output=True, text=True, timeout=600)
    silences, start = [], None
    for line in p.stderr.splitlines():
        m = re.search(r"silence_start: ([\d.]+)", line)
        if m:
            start = float(m.group(1))
        m = re.search(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", line)
        if m and start is not None:
            silences.append({"start": round(start, 2),
                             "end": round(float(m.group(1)), 2),
                             "length": round(float(m.group(2)), 2)})
            start = None
    return silences


def plain_error(e):
    """Students never see raw yt-dlp / ONNX dumps."""
    m = str(e)
    low = m.lower()
    if "video is unavailable" in low or "private video" in low:
        return ("That video is unavailable from Sliver's server. It may "
                "be private, removed, or blocked in the server's country "
                "even though it plays on your phone. Try another link, "
                "or upload the file / paste a Drive or Dropbox link.")
    if "bad allocation" in low or "onnxruntime" in low or "out of memory" in low:
        return ("Sliver ran out of memory on that long video. It now "
                "transcribes in small pieces, so please try again. If "
                "it still fails, send a shorter link or the audio file.")
    if is_bot_block(m):
        return m[:500]
    return m[:500]


def transcribe(wav: Path):
    """Chunked transcription: 5-minute pieces, no ONNX VAD.

    vad_filter=True loads Silero VAD through ONNX Runtime over the
    whole file; on a 45-minute episode that allocated until it died
    (Pow node bad allocation) on the 2 GB VPS. Chunking also caps
    faster-whisper's own audio/mel buffers. Timestamps are offset
    back to the full video. One chunk in memory at a time."""
    global _whisper
    try:
        duration = probe_duration(wav)
    except Exception:
        duration = 0
    chunk = WHISPER_CHUNK_SECONDS
    starts = [0.0]
    if duration > chunk:
        starts = [float(t) for t in range(0, int(duration), chunk)]
    out_segments, language = [], None
    with _whisper_lock:  # one transcription at a time, model is shared
        if _whisper is None:
            from faster_whisper import WhisperModel
            _whisper = WhisperModel(WHISPER_MODEL, device="cpu",
                                    compute_type="int8",
                                    cpu_threads=WHISPER_THREADS,
                                    num_workers=1)
        for i, start in enumerate(starts):
            piece = wav
            if len(starts) > 1:
                piece = wav.parent / f"chunk_{i:03d}.wav"
                run(["ffmpeg", "-y", "-ss", str(start), "-t", str(chunk),
                     "-i", str(wav), "-vn", "-ar", "16000", "-ac", "1",
                     str(piece)], timeout=300)
            try:
                # VAD per 5-minute chunk only: bounded ONNX allocation,
                # still filters silence/music. If memory is still too
                # tight on the small VPS, retry that chunk without VAD
                # instead of failing the whole job.
                try:
                    segments, info = _whisper.transcribe(
                        str(piece), vad_filter=True, beam_size=1,
                        temperature=0.0, condition_on_previous_text=False)
                    segments = list(segments)
                except Exception as e:
                    if "bad allocation" not in str(e).lower() and \
                            "onnx" not in str(e).lower():
                        raise
                    gc.collect()
                    segments, info = _whisper.transcribe(
                        str(piece), vad_filter=False, beam_size=1,
                        temperature=0.0, condition_on_previous_text=False)
                    segments = list(segments)
                language = language or info.language
                for s in segments:
                    text = s.text.strip()
                    if text:
                        out_segments.append({
                            "start": round(start + s.start, 2),
                            "end": round(start + s.end, 2), "text": text})
            finally:
                if piece != wav:
                    piece.unlink(missing_ok=True)
                gc.collect()
    return {"language": language or "unknown", "segments": out_segments}


def to_srt(transcript):
    def ts(t):
        h, m = int(t // 3600), int(t % 3600 // 60)
        return f"{h:02d}:{m:02d}:{t % 60:06.3f}".replace(".", ",")
    return "\n\n".join(
        f"{i}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text']}"
        for i, s in enumerate(transcript["segments"], 1)) + "\n"


def fmt_ts(t):
    t = max(0, int(round(t)))
    h, m, s = t // 3600, t % 3600 // 60, t % 60
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def transcript_text(title, url, duration, transcript):
    """AI-friendly export: header, then [timestamp] lines. The user sends
    this to any AI and asks for the best parts to cut."""
    lines = [
        f"Title: {title or 'Untitled'}",
        f"Source: {url}",
        f"Duration: {fmt_ts(duration) if duration else 'unknown'}",
        "",
        "Below is the full timestamped transcript of this video.",
        "Please suggest the best short clips to cut from it. For each clip,",
        "give the start timestamp and end timestamp, a hook title, and why",
        "that moment works. Timestamps are [minutes:seconds] or",
        "[hours:minutes:seconds] from the start of the video.",
        "",
        "TRANSCRIPT",
        "",
    ]
    lines += [f"[{fmt_ts(s['start'])}] {s['text']}"
              for s in transcript["segments"]]
    return "\n".join(lines) + "\n"


def make_pdf(text):
    """Minimal dependency-free text PDF (Helvetica, paginated)."""
    wrapped = []
    for line in text.splitlines():
        wrapped += textwrap.wrap(line, 92) or [""]
    per_page, pages = 46, []
    for i in range(0, len(wrapped), per_page):
        chunk = wrapped[i:i + per_page]
        ops = ["BT /F1 11 Tf 48 792 Td 15 TL"]
        for j, line in enumerate(chunk):
            esc = (line.replace("\\", "\\\\").replace("(", "\\(")
                       .replace(")", "\\)"))
            esc = esc.encode("latin-1", "replace").decode("latin-1")
            ops.append(f"({esc}) Tj" + (" T*" if j < len(chunk) - 1 else ""))
        ops.append("ET")
        pages.append("\n".join(ops).encode("latin-1", "replace"))
    objects, offsets = [], []
    def add(body):
        objects.append(body if isinstance(body, bytes) else body.encode())
        return len(objects)
    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids = []
    for stream in pages:
        content = add(b"<< /Length " + str(len(stream)).encode() +
                      b" >>\nstream\n" + stream + b"\nendstream")
        page_ids.append((content, None))
    kids = []
    for content, _ in page_ids:
        kids.append(add(f"<< /Type /Page /Parent {{PAGES}} /MediaBox "
                        f"[0 0 612 842] /Contents {content} 0 R "
                        f"/Resources << /Font << /F1 {font} 0 R >> >> >>"))
    pages_id = add("<< /Type /Pages /Kids [" +
                   " ".join(f"{k} 0 R" for k in kids) +
                   f"] /Count {len(kids)} >>")
    objects = [o.replace(b"{PAGES}", str(pages_id).encode()) for o in objects]
    catalog = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>")
    out = bytearray(b"%PDF-1.4\n")
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def make_docx(text, path: Path):
    """Minimal .docx (Word document) with stdlib zipfile only."""
    paras = "".join(
        f"<w:p><w:r><w:t xml:space=\"preserve\">{xml_escape(line)}</w:t></w:r></w:p>"
        for line in text.splitlines())
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body>' + paras +
                "</w:body></w:document>")
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/'
                     '2006/content-types"><Default Extension="rels" ContentType='
                     '"application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/word/document.xml" ContentType='
                     '"application/vnd.openxmlformats-officedocument.'
                     'wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships"><Relationship Id="rId1" Type="http://schemas.'
            'openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
            ' Target="word/document.xml"/></Relationships>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)


def clean_ranges(ranges, duration):
    out = []
    for r in ranges or []:
        start, end = float(r["start"]), float(r["end"])
        start = max(0.0, start)
        if duration:
            end = min(end, float(duration))
        if end <= start:
            raise RuntimeError("End time must be after start time.")
        if end - start > 3600:
            raise RuntimeError("One segment can be at most 1 hour. "
                               "Split it into smaller ranges.")
        out.append((start, end))
    return out[:10]


def download_segment(url, fmt, start, end, out: Path, workdir: Path):
    """Grab ONLY the typed range, so a few MB downloads instead of the
    whole large file. Falls back to full download + ffmpeg trim."""
    sel = (f"{fmt}+bestaudio/bv*[height<=720]+ba/b[height<=720]/b" if fmt
           else "bv*[height<=720]+ba/b[height<=720]/b")
    last = None
    for attempt in range(2):  # flaky networks: one clean retry
        try:
            return _download_segment_once(url, sel, start, end, out, workdir)
        except Exception as e:
            last = e
            out.unlink(missing_ok=True)
            if is_bot_block(e):
                break  # retrying a bot check only makes it worse
    raise last


def _download_segment_once(url, sel, start, end, out, workdir):
    fmt = None
    try:
        run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", sel,
             "--download-sections", f"*{start}-{end}",
             "--force-keyframes-at-cuts",
             "--merge-output-format", "mp4", "-o", str(out), url])
        if not out.exists():
            cands = sorted(workdir.glob(out.stem + ".*"))
            if cands:
                cands[0].rename(out)
        if out.exists() and out.stat().st_size > 0:
            return out
        raise RuntimeError("segment download produced no file")
    except Exception as e:
        if is_bot_block(e):
            raise
        src = workdir / "source.mp4"
        download_source(url, fmt, src)
        run(["ffmpeg", "-y", "-ss", str(start), "-to", str(end),
             "-i", str(src), "-c", "copy", "-avoid_negative_ts",
             "make_zero", str(out)])
        src.unlink(missing_ok=True)       # source never kept
        return out


def _queue_worker():
    while True:
        job_id, body = _job_queue.get()
        try:
            do_job(job_id, body)
        except Exception:
            pass  # do_job records its own failure in the DB
        finally:
            _job_queue.task_done()


def _recover_jobs():
    """After a restart, queued/working jobs go back in line (payload
    is stored), instead of sitting stuck at 'working' forever."""
    with _lock, db() as c:
        rows = c.execute(
            "SELECT id, payload FROM jobs WHERE status IN ('queued','working')"
            " AND payload IS NOT NULL ORDER BY created").fetchall()
        c.execute("UPDATE jobs SET status='queued' WHERE status='working'")
    for r in rows:
        _job_queue.put((r["id"], JobIn(**json.loads(r["payload"]))))


for _ in range(CONCURRENCY):
    threading.Thread(target=_queue_worker, daemon=True).start()
_recover_jobs()


def queue_position(job_id):
    with db() as c:
        row = c.execute("SELECT created, status FROM jobs WHERE id=?",
                        (job_id,)).fetchone()
        if not row or row["status"] != "queued":
            return 0
        ahead = c.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','working')"
            " AND created < ?", (row["created"],)).fetchone()[0]
    return ahead + 1


@app.post("/jobs")
def create_job(body: JobIn, x_worker_key: str = Header(None)):
    check_key(x_worker_key)
    if shutil.disk_usage(DATA_DIR).free / 1e9 < MIN_FREE_GB:
        raise HTTPException(507, "Sliver storage is full right now. "
                                 "Try again in a few hours.")
    with _lock, db() as c:
        mine = c.execute(
            "SELECT COUNT(*) FROM jobs WHERE user_id=? AND"
            " status IN ('queued','working')", (body.user_id,)).fetchone()[0]
        total = c.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','working')"
        ).fetchone()[0]
    if mine >= MAX_PER_USER:
        raise HTTPException(429, f"You already have {MAX_PER_USER} jobs "
                                 "in line. Wait for one to finish.")
    if total >= MAX_QUEUE:
        raise HTTPException(429, "Sliver queue is full right now. "
                                 "Try again in a few minutes.")
    job_id = uuid.uuid4().hex[:16]
    now = time.time()
    with _lock, db() as c:
        c.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, body.user_id, body.url, None, body.kind, "queued",
                   None, now, now + TTL_SECONDS, None,
                   body.model_dump_json()))
    _job_queue.put((job_id, body))
    return {"job_id": job_id, "status": "queued",
            "position": queue_position(job_id)}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, x_worker_key: str = Header(None)):
    check_key(x_worker_key)
    with db() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, "job not found (it may have expired)")
    out = dict(row)
    out.pop("payload", None)
    out["result"] = json.loads(out["result"]) if out["result"] else None
    out["position"] = queue_position(job_id)
    return out


@app.get("/users/{user_id}/jobs")
def user_jobs(user_id: str, x_worker_key: str = Header(None)):
    """Per-account queue: survives the user leaving and coming back."""
    check_key(x_worker_key)
    with db() as c:
        rows = c.execute(
            "SELECT * FROM jobs WHERE user_id=? ORDER BY created DESC LIMIT 50",
            (user_id,)).fetchall()
    jobs = []
    for r in rows:
        j = dict(r)
        j.pop("payload", None)
        j["result"] = json.loads(j["result"]) if j["result"] else None
        jobs.append(j)
    return {"jobs": jobs}


@app.get("/files/{token}")
def download_file(token: str):
    """Unguessable token = the key. File deletes itself after download."""
    with _lock, db() as c:
        row = c.execute("SELECT * FROM files WHERE token=?", (token,)).fetchone()
        if not row or row["expires"] < time.time():
            raise HTTPException(410, "This file has expired and was deleted.")
        c.execute("UPDATE files SET downloaded=downloaded+1 WHERE token=?", (token,))
    path = Path(row["path"])
    if not path.exists():
        raise HTTPException(410, "This file has expired and was deleted.")
    data = path.read_bytes()
    path.unlink(missing_ok=True)          # auto-delete after download
    with _lock, db() as c:
        c.execute("DELETE FROM files WHERE token=?", (token,))
    from fastapi.responses import Response
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition":
                             f'attachment; filename="{row["name"]}"'})


# ---------------------------------------------------------------- sweeper
def sweep():
    while True:
        time.sleep(300)
        now = time.time()
        with _lock, db() as c:
            expired = c.execute("SELECT * FROM files WHERE expires<?",
                                (now,)).fetchall()
            for r in expired:
                Path(r["path"]).unlink(missing_ok=True)
            c.execute("DELETE FROM files WHERE expires<?", (now,))
            old = c.execute("SELECT * FROM jobs WHERE expires<?", (now,)).fetchall()
            for r in old:
                shutil.rmtree(job_dir(r["user_id"], r["id"]), ignore_errors=True)
            c.execute("DELETE FROM jobs WHERE expires<?", (now,))


threading.Thread(target=sweep, daemon=True).start()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8787)))
