import { readFileSync } from "node:fs";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

const port = Number(process.argv[2] ?? 8799);
const mf = new Miniflare(
  convertV4MiniflareOptions({
    host: "127.0.0.1",
    port,
    modules: true,
    script: readFileSync(new URL("./worker.mjs", import.meta.url), "utf8"),
    compatibilityDate: "2026-03-08",
    d1Databases: { DB: "conformance-default", DB_OTHER: "conformance-other" },
  }),
);
await mf.ready;
console.log(`d1-bridge listening on ${port}`);
for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => mf.dispose().then(() => process.exit(0)));
