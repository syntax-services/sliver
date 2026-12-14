"""
Sliver folder links — paste a folder, get everything sorted.

Campaigns hand out folder links, not single videos: a Google Drive
folder, a Dropbox share, a YouTube playlist, a Ci Media Cloud mediabox
(Social Reckoning clip bank), or some random page full of asset links.
This module detects the source from the URL alone, lists what is inside
(recursing into subfolders), and groups it video / audio / image /
document / other, so the user taps one video and the normal transcript
+ segment flow takes over. No AI, no API keys, no accounts: public
"anyone with the link" shares only, read the same way a browser reads
them.
"""
import html as html_lib
import ipaddress
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_ITEMS = 500
MAX_DEPTH = 4

VIDEO_EXT = {"mp4", "mov", "mkv", "webm", "avi", "m4v", "mpg", "mpeg",
             "wmv", "flv", "3gp", "ts", "m3u8"}
AUDIO_EXT = {"mp3", "wav", "m4a", "aac", "ogg", "flac", "opus", "wma", "aiff"}
IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "tif",
             "tiff", "heic", "avif", "psd", "ai"}
DOC_EXT = {"pdf", "doc", "docx", "txt", "md", "rtf", "odt", "xls", "xlsx",
           "csv", "ppt", "pptx", "srt", "vtt", "ass", "json", "xml"}
GROUPS = ("video", "audio", "image", "document", "folder", "other")


def fmt_size(n):
    if not n:
        return None
    n = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def ext_of(name_or_url):
    path = urllib.parse.urlsplit(name_or_url).path
    base = urllib.parse.unquote(path.rsplit("/", 1)[-1])
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def group_of(name, mime=None, kind=None):
    if kind and kind.lower() == "folder":
        return "folder"
    if mime:
        top = mime.split("/")[0]
        if top in ("video", "audio", "image"):
            return top
        if top in ("text", "application"):
            return "document"
    ext = ext_of(name)
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in IMAGE_EXT:
        return "image"
    if ext in DOC_EXT:
        return "document"
    return "other"


def make_item(name, url, size=None, duration=None, mime=None, kind=None,
              path=None, thumbnail=None):
    name = html_lib.unescape(str(name or "Untitled")).strip() or "Untitled"
    return {
        "name": name, "url": url, "type": group_of(name, mime, kind),
        "ext": ext_of(name) or None,
        "size": int(size) if size else None, "size_label": fmt_size(size),
        "duration": float(duration) if duration else None,
        "path": path or name, "thumbnail": thumbnail,
    }


def grouped(source, title, url, items):
    groups = {g: [] for g in GROUPS}
    for it in items[:MAX_ITEMS]:
        groups[it["type"]].append(it)
    for g in groups.values():
        g.sort(key=lambda x: x["path"].lower())
    return {
        "type": "folder", "source": source, "title": title or "Folder",
        "url": url, "groups": groups,
        "counts": {g: len(v) for g, v in groups.items()},
        "total": sum(len(v) for v in groups.values()),
    }


# ------------------------------------------------------------------ http
def _guard_host(url):
    """Refuse to fetch private/loopback addresses (SSRF guard)."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if host in ("localhost",) or host.endswith(".local"):
        raise ValueError("That link points inside a private network.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("That link points inside a private network.")
        return
    except ValueError as e:
        if "private network" in str(e):
            raise
    # Note: no resolved-IP check. Behind an egress proxy every public
    # hostname resolves to the proxy's private address, so that check
    # would block the whole internet. Literal private IPs and local
    # names are still refused above.


class Http:
    """Cookie-aware fetcher (requests: urllib is flaky through some
    egress proxies). SLIVER_INSECURE_TLS=1 is only for dev machines
    behind a TLS-intercepting proxy, same as the worker."""

    def __init__(self):
        import requests
        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        self.verify = os.environ.get("SLIVER_INSECURE_TLS") != "1"

    def fetch(self, url, data=None, headers=None, timeout=30,
              max_bytes=8 * 1024 * 1024):
        _guard_host(url)
        last = None
        for attempt in range(3):
            try:
                r = self.session.request(
                    "POST" if data is not None else "GET", url, data=data,
                    headers=headers, timeout=timeout, verify=self.verify)
                return r.status_code, r.url, dict(r.headers), \
                    r.content[:max_bytes]
            except Exception as e:
                last = e
                if attempt == 2:
                    raise
        raise last

    def text(self, url, **kw):
        status, final, headers, body = self.fetch(url, **kw)
        charset = "utf-8"
        m = re.search(r"charset=([\w-]+)", headers.get("Content-Type", ""))
        if m:
            charset = m.group(1)
        return status, final, body.decode(charset, "replace")

    def cookie(self, name):
        return self.session.cookies.get(name)


# -------------------------------------------------------------- detection
def detect(url):
    """Return (source, kind). kind: folder | playlist | file | page."""
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    path, q = u.path, urllib.parse.parse_qs(u.query)
    if host.endswith("cimediacloud.com") and not host.startswith("io."):
        if path.startswith(("/r/", "/mediaboxes")):
            return "cimediacloud", "folder"
        return "cimediacloud", "page"
    if host in ("drive.google.com", "docs.google.com"):
        if "/folders/" in path or (path.startswith("/drive") and "id" in q
                                   and "/file/" not in path):
            return "drive", "folder"
        return "drive", "file"
    if host.endswith("dropbox.com"):
        if re.search(r"/scl/fo/|/sh/", path):
            return "dropbox", "folder"
        return "dropbox", "file"
    if host.endswith("youtube.com") or host == "youtu.be" \
            or host.endswith("youtube-nocookie.com"):
        if "list" in q and (path == "/playlist" or "v" not in q):
            return "youtube", "playlist"
        if path.startswith(("/channel/", "/@", "/c/", "/user/")):
            return "youtube", "playlist"
        return "youtube", "file"
    if ext_of(url) in VIDEO_EXT | AUDIO_EXT:
        return "direct", "file"
    return "web", "page"


def drive_id(url):
    m = re.search(r"/(?:folders|file/d|d)/([A-Za-z0-9_-]{10,})", url)
    if m:
        return m.group(1)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    return (q.get("id") or [None])[0]


def dropbox_raw(url):
    """Dropbox file share -> direct bytes (raw=1)."""
    u = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(u.query)
    q.pop("dl", None)
    q["raw"] = ["1"]
    return urllib.parse.urlunsplit(
        u._replace(query=urllib.parse.urlencode(q, doseq=True)))


# --------------------------------------------------------- google drive
def list_drive(url):
    fid = drive_id(url)
    if not fid:
        raise ValueError("Could not find the folder id in that Drive link.")
    http = Http()
    items, title = [], None

    def walk(folder_id, prefix, depth):
        nonlocal title
        _, _, page = http.text(
            f"https://drive.google.com/embeddedfolderview?id={folder_id}#list")
        if title is None:
            m = re.search(r"<title>([^<]+)</title>", page)
            title = html_lib.unescape(m.group(1)).strip() if m else "Drive folder"
        if "flip-entry" not in page:
            raise ValueError(
                "That Drive folder is not public. Set sharing to "
                "'Anyone with the link' and paste it again.")
        for m in re.finditer(
                r'class="flip-entry" id="entry-([A-Za-z0-9_-]+)".{0,900}?'
                r'flip-entry-title">([^<]+)</div>', page, re.S):
            eid, name = m.group(1), html_lib.unescape(m.group(2))
            block = m.group(0)
            is_folder = "/drive/folders/" in block or "folder" in block.split(
                "flip-entry-list-icon")[-1][:200].lower() \
                and not ext_of(name)
            path = f"{prefix}/{name}" if prefix else name
            if is_folder and depth < MAX_DEPTH:
                walk(eid, path, depth + 1)
            elif is_folder:
                items.append(make_item(
                    name, f"https://drive.google.com/drive/folders/{eid}",
                    kind="folder", path=path))
            else:
                items.append(make_item(
                    name, f"https://drive.google.com/file/d/{eid}/view",
                    path=path))
            if len(items) >= MAX_ITEMS:
                return

    walk(fid, "", 0)
    return grouped("drive", title, url, items)


# --------------------------------------------------------------- dropbox
_DBX_RE = re.compile(r"/scl/(fo|fi)/([^/]+)/([^/?]+)")


def list_dropbox(url):
    m = _DBX_RE.search(url)
    if not m and "/sh/" not in url:
        raise ValueError("That Dropbox link does not look like a shared folder.")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    rlkey = (q.get("rlkey") or [""])[0]
    http = Http()
    _, _, page = http.text(url)
    tm = re.search(r"<title>Dropbox - (.+?) - Simplify", page)
    title = html_lib.unescape(tm.group(1)) if tm else "Dropbox folder"
    items = []

    if m:
        link_key, root_hash = m.group(2), m.group(3)
    else:  # old /sh/<key>/<hash> links
        parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
        link_key, root_hash = parts[1], parts[2]

    def listing(secure_hash, sub_path):
        token = http.cookie("__Host-js_csrf")
        fields = {"t": token or "", "link_key": link_key,
                  "secure_hash": secure_hash, "rlkey": rlkey,
                  "sub_path": sub_path, "link_type": "s"}
        entries, voucher = [], None
        while True:
            if voucher:
                fields["voucher"] = voucher
            _, _, _, body = http.fetch(
                "https://www.dropbox.com/list_shared_link_folder_entries",
                data=urllib.parse.urlencode(fields).encode(),
                headers={"X-Requested-With": "XMLHttpRequest",
                         "Referer": url})
            data = json.loads(body)
            entries += data.get("entries") or []
            if not data.get("has_more_entries"):
                return entries
            voucher = data.get("next_request_voucher")
            if not voucher:
                return entries

    def walk(secure_hash, sub_path, prefix, depth):
        for e in listing(secure_hash, sub_path):
            name = e.get("filename") or "Untitled"
            href = e.get("href") or ""
            path = f"{prefix}/{name}" if prefix else name
            if e.get("is_dir"):
                cm = _DBX_RE.search(href)
                if cm and depth < MAX_DEPTH:
                    walk(cm.group(3), f"{sub_path}/{name}", path, depth + 1)
                else:
                    items.append(make_item(name, href, kind="folder", path=path))
            else:
                items.append(make_item(name, dropbox_raw(href),
                                       size=e.get("bytes"), path=path))
            if len(items) >= MAX_ITEMS:
                return

    walk(root_hash, "", "", 0)
    if not items:
        raise ValueError("That Dropbox folder looks empty or is not public.")
    return grouped("dropbox", title, url, items)


# ---------------------------------------------------------- ci media cloud
def list_cimediacloud(url):
    """Public mediabox (campaign clip banks). The share page names the
    mediabox id; contents list without an account when it is Public."""
    http = Http()
    _, final, page = http.text(url)
    m = re.search(r'mediaBoxId:\s*"([a-f0-9]{16,})"', page) \
        or re.search(r"/mediaboxes/([a-f0-9]{16,})", final)
    if not m:
        raise ValueError("Could not find the mediabox in that Ci Media link.")
    mid = m.group(1)
    api = "https://api.cimediacloud.com"
    title = "Ci Media Cloud folder"
    try:
        _, _, _, body = http.fetch(f"{api}/mediaboxes/{mid}/open",
                                   data=b"{}", timeout=45,
                                   headers={"Content-Type": "application/json"})
        title = json.loads(body).get("name") or title
    except Exception:
        pass
    items = []

    def contents(folder_id):
        u = f"{api}/mediaboxes/{mid}/contents" if not folder_id else \
            f"{api}/mediaboxes/{mid}/folders/{folder_id}/contents"
        out, offset = [], 0
        while True:
            _, _, _, body = http.fetch(f"{u}?limit=100&offset={offset}", max_bytes=64*1024*1024)
            data = json.loads(body)
            out += data.get("items") or []
            offset += len(data.get("items") or [])
            if offset >= (data.get("count") or 0) or not data.get("items"):
                return out

    def walk(folder_id, prefix, depth):
        for it in contents(folder_id):
            name = it.get("name") or "Untitled"
            path = f"{prefix}/{name}" if prefix else name
            if it.get("kind") == "Folder":
                if depth < MAX_DEPTH:
                    walk(it["id"], path, depth + 1)
                else:
                    items.append(make_item(name, url, kind="folder", path=path))
            else:
                thumbs = it.get("thumbnails") or []
                items.append(make_item(
                    name, it.get("hlsPlaylistUrl") or url,
                    size=it.get("size"), duration=it.get("runtime"),
                    path=path,
                    thumbnail=thumbs[0].get("location") if thumbs else None))
            if len(items) >= MAX_ITEMS:
                return

    walk(None, "", 0)
    if not items:
        raise ValueError("That Ci Media folder looks empty or needs a login.")
    return grouped("cimediacloud", title, url, items)


# --------------------------------------------------------------- youtube
def list_youtube(url, run):
    out = run(["yt-dlp", "--flat-playlist", "--dump-single-json",
               "--no-warnings", "--playlist-end", str(MAX_ITEMS), url],
              timeout=180)
    info = json.loads(out)
    items = []
    for e in info.get("entries") or []:
        if not e:
            continue
        vid = e.get("id")
        link = e.get("url") or (f"https://www.youtube.com/watch?v={vid}"
                                if vid else None)
        if link and not link.startswith("http"):
            link = f"https://www.youtube.com/watch?v={link}"
        if not link:
            continue
        items.append(make_item(e.get("title") or vid or "Video", link,
                               duration=e.get("duration"), mime="video/mp4",
                               thumbnail=e.get("thumbnail")))
    if not items:
        raise ValueError("No videos found in that playlist.")
    return grouped("youtube", info.get("title") or "YouTube playlist",
                   url, items)


def list_ytdlp_generic(url, run):
    """Any other site yt-dlp understands as a playlist/collection."""
    out = run(["yt-dlp", "--flat-playlist", "--dump-single-json",
               "--no-warnings", "--playlist-end", str(MAX_ITEMS), url],
              timeout=180)
    info = json.loads(out)
    entries = [e for e in (info.get("entries") or []) if e]
    if len(entries) < 2:
        raise ValueError("not a collection")
    items = []
    for e in entries:
        link = e.get("url") or e.get("webpage_url")
        if not link:
            continue
        if not link.startswith("http"):
            link = urllib.parse.urljoin(url, link)
        items.append(make_item(e.get("title") or link, link,
                               duration=e.get("duration"), mime="video/mp4",
                               thumbnail=e.get("thumbnail")))
    if not items:
        raise ValueError("not a collection")
    host = urllib.parse.urlsplit(url).hostname or "web"
    return grouped(host, info.get("title") or host, url, items)


# ------------------------------------------------------------ generic web
_MEDIA_HINT = re.compile(
    r"(youtube\.com/watch|youtu\.be/|drive\.google\.com/file|"
    r"dropbox\.com/scl/fi/|vimeo\.com/\d+)", re.I)


def list_generic(url):
    http = Http()
    _, final, page = http.text(url)
    tm = re.search(r"<title[^>]*>([^<]+)</title>", page, re.I)
    title = html_lib.unescape(tm.group(1)).strip() if tm else final
    seen, items = set(), []
    for m in re.finditer(
            r'''(?:href|src|data-src|content)\s*=\s*["']([^"']+)["']''',
            page, re.I):
        link = html_lib.unescape(m.group(1)).strip()
        if not link or link.startswith(("#", "javascript:", "mailto:",
                                         "data:", "tel:")):
            continue
        link = urllib.parse.urljoin(final, link)
        if link in seen:
            continue
        seen.add(link)
        ext = ext_of(link)
        if ext in VIDEO_EXT | AUDIO_EXT | IMAGE_EXT | DOC_EXT \
                or _MEDIA_HINT.search(link):
            name = urllib.parse.unquote(
                urllib.parse.urlsplit(link).path.rsplit("/", 1)[-1]) or link
            items.append(make_item(name, link))
        if len(items) >= MAX_ITEMS:
            break
    if not items:
        raise ValueError(
            "No video, audio, image or document links found on that page. "
            "If it needs a login, Sliver cannot see inside it.")
    return grouped("web", title, url, items)


def list_folder(url, run):
    """Detect the source and list it. `run` is the worker's yt-dlp runner."""
    source, kind = detect(url)
    if source == "drive" and kind == "folder":
        return list_drive(url)
    if source == "dropbox" and kind == "folder":
        return list_dropbox(url)
    if source == "cimediacloud":
        return list_cimediacloud(url)
    if source == "youtube" and kind == "playlist":
        return list_youtube(url, run)
    # unknown page: yt-dlp collection first, then plain link scraping
    try:
        return list_ytdlp_generic(url, run)
    except Exception:
        return list_generic(url)
