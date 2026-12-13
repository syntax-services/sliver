// Local dev only: serves public/ and proxies /api to the worker,
// exactly like Vercel will. Usage: WORKER_URL=http://127.0.0.1:8787 node dev-server.mjs
import http from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join } from "node:path";

const WORKER = process.env.WORKER_URL || "http://127.0.0.1:8787";
const KEY = process.env.WORKER_KEY || "dev-key-change-me";
const types = { ".html": "text/html", ".css": "text/css", ".js": "text/javascript" };

http.createServer(async (req, res) => {
  if (req.url.startsWith("/api/")) {
    const path = req.url.slice(5);
    if (path === "config") {
      res.setHeader("Content-Type", "application/json");
      return res.end(JSON.stringify({ supabaseUrl: null, supabaseAnonKey: null }));
    }
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const r = await fetch(`${WORKER}/${path}`, {
      method: req.method,
      headers: { "x-worker-key": KEY, "Content-Type": "application/json" },
      body: req.method === "GET" ? undefined : Buffer.concat(chunks),
    });
    res.statusCode = r.status;
    r.headers.forEach((v, k) => { if (k !== "content-encoding") res.setHeader(k, v); });
    return res.end(Buffer.from(await r.arrayBuffer()));
  }
  const file = req.url === "/" ? "index.html" : req.url.slice(1);
  try {
    const data = await readFile(join("public", file));
    res.setHeader("Content-Type", types[extname(file)] || "application/octet-stream");
    res.end(data);
  } catch { res.statusCode = 404; res.end("not found"); }
}).listen(3000, () => console.log("Sliver dev http://127.0.0.1:3000"));
