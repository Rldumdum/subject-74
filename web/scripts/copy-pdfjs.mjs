// Copies pdf.js runtime assets into public/pdfjs (run by `postinstall`).
// The worker, plus wasm decoders (JBIG2/JPEG2000, used by scanned pages), standard fonts and
// CMaps, which pdf.js fetches at runtime from the URLs given in getDocument().
import { cpSync, rmSync } from "node:fs";

const src = "node_modules/pdfjs-dist";
const dest = "public/pdfjs";
rmSync(dest, { recursive: true, force: true });
cpSync(`${src}/legacy/build/pdf.worker.min.mjs`, `${dest}/pdf.worker.min.mjs`);
for (const dir of ["wasm", "standard_fonts", "cmaps"]) cpSync(`${src}/${dir}`, `${dest}/${dir}`, { recursive: true });
rmSync("public/pdf.worker.min.mjs", { force: true }); // old location
console.log("pdf.js assets copied to public/pdfjs");
