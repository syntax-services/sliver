// Vercel serverless proxy: browser -> here -> worker on our VPS.
// The worker key never reaches the browser. When Supabase is configured,
// a valid user session is required for job creation.
export default async function handler(req, res) {
  const parts = [].concat(req.query.path || []);
  if (parts.join("/") === "config") {
    return res.json({
      supabaseUrl: process.env.NEXT_PUBLIC_SUPABASE_URL || null,
      supabaseAnonKey: process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || null,
    });
  }
  const worker = process.env.WORKER_URL;
  if (!worker) return res.status(503).json({ error: "Worker not connected yet." });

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
  // file download: stream bytes through, keep filename
  const buf = Buffer.from(await r.arrayBuffer());
  res.setHeader("Content-Type", "application/octet-stream");
  const disp = r.headers.get("content-disposition");
  if (disp) res.setHeader("Content-Disposition", disp);
  return res.status(r.status).send(buf);
}
