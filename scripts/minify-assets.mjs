import { mkdirSync, readdirSync, readFileSync, rmSync, watch, writeFileSync } from "node:fs";
import path from "node:path";
import { transform as minifyCss } from "lightningcss";
import { minify as minifyJs } from "vite";

const ROOT = process.cwd();
const STATIC_DIR = path.join(ROOT, "app", "static");
const DIST_DIR = path.join(STATIC_DIR, "dist");
const CSS_DIR = path.join(STATIC_DIR, "css");
const JS_DIR = path.join(STATIC_DIR, "js");

async function buildAssets() {
  rmSync(DIST_DIR, { recursive: true, force: true });
  mkdirSync(path.join(DIST_DIR, "css"), { recursive: true });
  mkdirSync(path.join(DIST_DIR, "js"), { recursive: true });

  const manifest = {};
  let rawBytes = 0;
  let minBytes = 0;

  const cssFiles = readdirSync(CSS_DIR)
    .filter((name) => name.endsWith(".css"))
    .sort();
  for (const name of cssFiles) {
    const srcPath = path.join(CSS_DIR, name);
    const raw = readFileSync(srcPath);
    const { code } = minifyCss({
      filename: name,
      code: raw,
      minify: true,
    });
    const outName = name.replace(/\.css$/, ".min.css");
    writeFileSync(path.join(DIST_DIR, "css", outName), code);
    manifest[`css/${name}`] = `dist/css/${outName}`;
    rawBytes += raw.byteLength;
    minBytes += code.byteLength;
  }

  const jsFiles = readdirSync(JS_DIR)
    .filter((name) => name.endsWith(".js"))
    .sort();
  for (const name of jsFiles) {
    const srcPath = path.join(JS_DIR, name);
    const raw = readFileSync(srcPath, "utf8");
    const result = await minifyJs(name, raw, { compress: true, mangle: true });
    if (result.errors?.length) {
      throw new Error(`Failed to minify js/${name}: ${result.errors[0].message}`);
    }
    const outName = name.replace(/\.js$/, ".min.js");
    const outBuf = Buffer.from(result.code, "utf8");
    writeFileSync(path.join(DIST_DIR, "js", outName), outBuf);
    manifest[`js/${name}`] = `dist/js/${outName}`;
    rawBytes += Buffer.byteLength(raw, "utf8");
    minBytes += outBuf.byteLength;
  }

  const sortedManifest = Object.fromEntries(
    Object.entries(manifest).sort(([a], [b]) => a.localeCompare(b)),
  );
  writeFileSync(
    path.join(DIST_DIR, "manifest.json"),
    `${JSON.stringify(sortedManifest, null, 2)}\n`,
    "utf8",
  );

  const savedPct = rawBytes ? Math.round(((rawBytes - minBytes) / rawBytes) * 100) : 0;
  console.log(
    `Minified ${cssFiles.length} CSS + ${jsFiles.length} JS files: ` +
      `${(rawBytes / 1024).toFixed(1)} KB -> ${(minBytes / 1024).toFixed(1)} KB (-${savedPct}%)`,
  );
}

await buildAssets();

if (process.argv.includes("--watch")) {
  console.log("Watching app/static/css and app/static/js for changes...");
  let timer = null;
  const trigger = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      buildAssets().catch((err) => console.error(err));
    }, 150);
  };
  watch(CSS_DIR, trigger);
  watch(JS_DIR, trigger);
}
