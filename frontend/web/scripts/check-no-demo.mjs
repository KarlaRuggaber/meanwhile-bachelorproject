// The normal build must not contain the demo (process/DemoPortal.md, section 8): no demo code, no snapshot.
// Run after `vite build`; fails the build when it finds either.
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const dist = join(dirname(fileURLToPath(import.meta.url)), "..", process.argv[2] ?? "dist");
const MARKERS = ["meanwhile-demo:", "demo-data/", "Demo – choose a view", "Reset demo", "crisis_help_de"];
const files = [];
const walk = (d) => readdirSync(d).forEach((f) => { const p = join(d, f); statSync(p).isDirectory() ? walk(p) : files.push(p); });
walk(dist);
const problems = [];
if (existsSync(join(dist, "demo-data"))) problems.push("dist/demo-data exists");
for (const f of files.filter((f) => /\.(js|css|html)$/.test(f))) {
  const text = readFileSync(f, "utf8");
  for (const m of MARKERS) if (text.includes(m)) problems.push(`${f}: contains ${JSON.stringify(m)}`);
}
if (problems.length) {
  console.error(problems.join("\n") + "\nthe normal build contains demo code or data");
  process.exit(1);
}
console.log(`no demo code or data in ${dist} (${files.length} files)`);
