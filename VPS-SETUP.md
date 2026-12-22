# Sliver on Victor's VPS — plain checklist (Dec 22, 2026)

## Does Sliver have a server already?
Yes, the code: `worker/worker.py` (FastAPI, port 8787) does scan,
transcript (Whisper), segment download (yt-dlp + ffmpeg), folder
listing, file tokens that delete after download, 6-hour cleanup.
Proved Dec 14 on Muse's computer. It is NOT running on any public
server yet — live site runs serverless fallback (YouTube scan +
captions transcript only, no segment). The VPS becomes that server.

## Your VPS, honest specs
AWS t3.small, Windows, eu-north-1, 2 vCPU, **2 GB RAM**, 100 GB disk.
Credits cover it to about mid-January 2027, then it stops unless
paid (~$47/month). 2 GB is small: one heavy job at a time, queue
for everybody else. That is now built in.

## Queue — yes, written and tested Dec 22
Before: every job spawned its own thread, unlimited — ten students
at once would crash the VPS. Now:
- FIFO queue, `SLIVER_CONCURRENCY=1` worker (raise only on bigger VPS)
- Max 3 jobs in line per person, max 50 total, plain error after that
- Job returns `position` (0 = working now, 2 = second in line)
- Jobs stored with payload in SQLite: VPS restart puts queued and
  working jobs back in line, nothing stuck at "working" forever
- Disk guard: under 5 GB free, new jobs refused with plain message
- Files delete after download or 6 hours, sweeper every 5 minutes
- Tested: 3 segment jobs queued position 0/2/3, 4th refused,
  health shows queue depth + disk free

## Speech-to-text choice (free, CPU, 2 GB)
Order of use: **YouTube captions first** (instant, free, already in
serverless fallback), Whisper only when no captions / non-YouTube.
- **faster-whisper `base.en` int8 — chosen.** ~150 MB, English-only
  model is sharper than multilingual base at same size, roughly
  3-5x realtime on 2 vCPU (1-hour video ≈ 12-20 min). Nigerian
  English accents: base.en handles clearly better than tiny.
- tiny: 4x faster, noticeably worse words. Only if queue gets long.
- small.en: better again but ~500 MB and ~1x realtime on this VPS,
  one long video blocks everyone for an hour. Not on t3.small.
- whisper.cpp: similar speed, more moving parts on Windows. Skip.
- Parakeet / Canary (NVIDIA): faster + accurate but model + runtime
  far too heavy for 2 GB RAM. Revisit only on a bigger VPS/GPU.
- Whisper large / distil-large: will not fit. No.
Upgrade path: t3.medium (4 GB) → small.en, concurrency still 1.
GPU instance → distil-large-v3, concurrency 2-3. Money decision,
not now.

## Victor RDP steps — one paste
1. RDP into the VPS, open **PowerShell as Administrator**.
2. Paste this one line, press Enter, wait ~10 minutes first time
   (downloads Python/ffmpeg/Node/Git/Caddy + Whisper model on
   first transcript):
   `irm https://raw.githubusercontent.com/syntax-services/sliver/main/worker/install-vps-windows.ps1 | iex`
3. It prints `WORKER_URL=https://<ip>.sslip.io` and `WORKER_KEY=...`
   at the end. Send Muse a screenshot of that block (or the two
   lines). Muse pastes them into Vercel env and redeploys.
   Victor copies nothing into Vercel/Supabase/Google himself.
4. One AWS click Muse cannot do without console access: EC2 →
   instance → Security → security group → inbound rules → add
   HTTP 80 and HTTPS 443 from anywhere. (Caddy needs 80 to get
   the free HTTPS certificate, 443 to serve.)
5. Done. Worker + Caddy auto-start on boot, restart on crash.
   Re-running the same one line updates code, key stays the same.

What the installer sets up: Python venv at C:\sliver\.venv,
ffmpeg, Node (yt-dlp JS runtime), data at C:\sliver\data,
base.en model, concurrency 1, Windows firewall 80/443 only
(8787 stays private behind Caddy HTTPS), scheduled tasks
SliverWorker + SliverCaddy as SYSTEM.

## Vercel side (Muse pastes)
- `WORKER_URL=https://<ip-with-dashes>.sslip.io`
- `WORKER_KEY=<printed key>` — same secret both sides, header
  `x-worker-key`, never reaches the browser (api proxy adds it)
- Redeploy, then verify live: /api/health mode host, scan,
  transcript, segment, queue position with 2 jobs.

## Limits to know
- Segment quality caps 720p, one segment max 1 hour, video max 4h.
- A 2-hour transcript with no captions ≈ 30-40 min in queue.
  Captions path is seconds — most YouTube links take that path.
- VPS public IP changing breaks the sslip.io name: re-run the
  one line, Muse updates WORKER_URL. Elastic IP avoids this.
- Mid-Jan 2027 credit end: decide paid VPS or move worker before
  then, or Sliver falls back to serverless scan+captions only.
