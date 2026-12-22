// D1-over-HTTP bridge for the conformance harness; see conformance/README.md
const decode = (p) =>
  p !== null && typeof p === "object" && "$b64" in p
    ? Uint8Array.from(atob(p.$b64), (c) => c.charCodeAt(0)).buffer
    : p;

const prepare = (db, { sql, params }) => {
  const stmt = db.prepare(sql);
  return params && params.length ? stmt.bind(...params.map(decode)) : stmt;
};

const shape = (r) => ({ results: r.results, meta: r.meta });

async function run(db, req) {
  switch (req.op) {
    case "raw":
      return await prepare(db, req).raw({ columnNames: !!req.columnNames });
    case "all":
      return shape(await prepare(db, req).all());
    case "batch":
      return (await db.batch(req.stmts.map((s) => prepare(db, s)))).map(shape);
    default:
      throw new Error(`unknown op ${req.op}`);
  }
}

export default {
  async fetch(request, env) {
    const req = await request.json();
    try {
      return Response.json({ ok: true, result: await run(env[req.db], req) });
    } catch (e) {
      return Response.json({ ok: false, error: String(e.message ?? e) });
    }
  },
};
