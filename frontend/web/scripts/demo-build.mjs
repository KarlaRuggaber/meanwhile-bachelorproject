// Copies the demo snapshot next to the demo build (process/DemoPortal.md, section 6). The snapshot lives outside
// public/, so the normal build never contains it; only this step puts it into dist-demo/demo-data/.
import { cpSync, existsSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const data = join(web, "..", "demo", "data");
const out = join(web, "dist-demo", "demo-data");
if (!existsSync(join(data, "logins.json"))) {
  console.error(`no snapshot in ${data}: run frontend/demo/snapshot.py first`);
  process.exit(1);
}
rmSync(out, { recursive: true, force: true });
cpSync(data, out, { recursive: true });
console.log(`copied the snapshot to ${out}`);
