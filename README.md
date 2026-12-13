# Sliver ◐

A free grabber for long, very large files, built for Victor's clipping
group on small phones (low RAM, low storage). **Sliver does not cut
clips.** It works in two scans:

1. **Transcript scan (the main purpose)** — paste a link and Whisper
   generates the full text of the video with second-by-second
   timestamps. Copy the whole thing, or download it as a PDF or a
   document file, and send it to any normal AI to ask for the best
   parts to cut. The export is AI-friendly: title, source link,
   duration, a short instruction for the AI, then timestamped lines.
2. **Download scan** — type the start timestamp and end timestamp your
   AI advised (the UI advises extending a little before and after, so
   you get the full moment for a shorter clip) and download **only that
   segment**, a few MB instead of the whole file. Then cut it properly
   in CapCut yourself. Multiple ranges per video can be queued.

## What it does

- **Scan first** — title, duration, thumbnail, available qualities with
  full file sizes, before anything downloads.
- **Transcript + exports** — local Whisper (tiny model, CPU, $0).
  Copy-all button, plus PDF, Word document (.docx), text file and
  captions (.srt) downloads. Search the words; tap a line to put its
  time in the segment Start box.
- **Segment download by timestamp range** — only the typed range is
  fetched (yt-dlp download-sections, accurate keyframe cuts), so a
  35-second moment from a 2GB movie is a few MB. Quality is selectable;
  smaller quality = less data.
- **Per-account queue** — jobs belong to your account (Supabase Auth:
  **Sign in with Google**, or email sign-in link). Leave, come back
  hours later, your transcript and segments are still waiting. Guests
  get a device queue until accounts are switched on.
- **Design** — simple old-school sheet layout. Everything square with
  sharp edges, no rounded buttons or elements, no shadows or effects.
  Plain and fast on cheap phones.
- **Small extras** — dead-space finder (silence detection), audio-only
  MP3, frame grab at any timestamp. Kept quiet below the two scans.

## Architecture

```
Phone browser
   │  static frontend (public/) + /api proxy (api/[...path].js)
   ▼
Vercel  ── WORKER_KEY stays server-side, never in the browser
   │
   ▼
Worker on our VPS (worker/worker.py, FastAPI)
   yt-dlp (scan / segment download) · ffmpeg (audio/frame/silence)
   faster-whisper tiny (transcribe, local, free)
   media in per-account folders on VPS disk, unguessable tokens
   │
Supabase (auth + metadata only: jobs/segments/transcripts, RLS per user)
   NO media in Supabase Storage — the 1GB free tier stays untouched.
```

## Auto-delete (no permanent storage)

- Any full source file is deleted the moment the job finishes.
- Each finished file (transcript exports, segments) deletes itself
  **after download**, or after **6 hours** (`SLIVER_TTL`), whichever
  comes first. A sweeper thread enforces expiry and removes expired
  job folders and queue rows.
- Downloads need an unguessable 24-char token; there is no directory
  listing and no guessable path.

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r worker/requirements.txt
WORKER_KEY=dev .venv/bin/python worker/worker.py      # :8787
WORKER_KEY=dev node dev-server.mjs                    # :3000
```

Needs `ffmpeg` and Node or Deno on PATH (yt-dlp uses it for YouTube
format lists). Behind a TLS-intercepting proxy only, add
`SLIVER_INSECURE_TLS=1` to the worker. Never set that on the VPS.

## Deploy

1. **Worker (VPS):** copy `worker/` to the server, create the venv,
   install `worker/requirements.txt`, set a long random `WORKER_KEY`,
   run via `worker/sliver-worker.service` (systemd) or the Dockerfile.
   Put it behind HTTPS (Caddy/nginx reverse proxy to :8787).
2. **Supabase:** create a new project in the Cutty/Snip organization,
   run `supabase/schema.sql` in the SQL editor, enable Email auth.
   Note the project ref from the project URL
   (`https://<PROJECT-REF>.supabase.co`) — it is needed below.
3. **Google sign-in** (code is already wired; it stays inactive until
   these values exist — no keys are invented or hard-coded):
   - In Google Cloud Console (console.cloud.google.com), in the
     Syntax Services project or a new one: APIs & Services →
     Credentials → Create credentials → OAuth client ID →
     Application type: **Web application**.
   - Authorized JavaScript origins: the live site origin, e.g.
     `https://<your-app>.vercel.app` (add `http://localhost:3000`
     for local testing).
   - Authorized redirect URI (exact):
     `https://<PROJECT-REF>.supabase.co/auth/v1/callback`
   - Copy the generated **Client ID** and **Client secret**.
   - In Supabase: Authentication → Providers → **Google** → enable,
     paste Client ID and Client secret, save.
   - In Supabase: Authentication → URL Configuration → Site URL =
     the live site origin; add Redirect URLs for the live origin and
     `http://localhost:3000`.
   - On Vercel set `NEXT_PUBLIC_SUPABASE_URL=https://<PROJECT-REF>.supabase.co`
     and `NEXT_PUBLIC_SUPABASE_ANON_KEY=<anon key from Supabase
     Settings → API>`. The Google client secret goes ONLY into
     Supabase, never into Vercel env or this repo.
4. **Vercel:** import this repo, set env vars from `.env.example`
   (`WORKER_URL`, `WORKER_KEY`, `NEXT_PUBLIC_SUPABASE_URL`,
   `NEXT_PUBLIC_SUPABASE_ANON_KEY`), deploy. Random `*.vercel.app`
   link is fine until a domain is chosen.

Cost: $0 beyond the VPS and free tiers already in use. Whisper runs
locally; there are no paid AI APIs anywhere in the stack. PDF and
.docx exports are generated with the Python standard library only.
