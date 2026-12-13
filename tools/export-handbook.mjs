// Export the embedded text and the matching page image from the same DjVu.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire, register } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [book, destination, packages] = process.argv.slice(2);
const require = createRequire(resolve(packages, "package.json"));
register("./djvu-resolve.mjs", import.meta.url);
const { PNG } = require("pngjs");
globalThis.self = globalThis;
globalThis.ImageData = class {
  constructor(width, height, rows) {
    if (rows) {
      Object.assign(this, {data: width, width: height, height: rows});
      return;
    }
    this.width = width;
    this.height = height;
    this.data = new Uint8ClampedArray(width * height * 4);
  }
};
const modulePath = require.resolve("djvujs-dist/library/src/DjVuDocument.js");
const {default: DjVuDocument} = await import(pathToFileURL(modulePath));
const original = readFileSync(book);
const sha256 = createHash("sha256").update(original).digest("hex");
if (sha256 !== "c8b73ad16edbed60e93dac061eb89d36044d7f32f1b8f395dad1723102b824af") {
  throw new Error("Проверьте редакцию и номера страниц справочника");
}
const document = new DjVuDocument(original.buffer.slice(
  original.byteOffset, original.byteOffset + original.byteLength
));
mkdirSync(destination, {recursive: true});
const pages = [];
for (let index = 1; index <= document.getPagesQuantity(); index++) {
  if (index < 59 || (index > 105 && index < 112) ||
      (index > 113 && index < 154) || index > 221) continue;
  const page = await document.getPage(index);
  const text = page.getText();
  if (!text.trim()) continue;
  const image = page.getImageData();
  const data = PNG.sync.write(image);
  writeFileSync(resolve(destination, index + ".png"), data);
  pages.push({
    page: index, text, width: image.width, height: image.height,
    digest: createHash("sha256").update(data).digest("hex")
  });
}
writeFileSync(resolve(destination, "pages.json"), JSON.stringify({sha256, pages}));
console.log("Страниц с текстом и растром", pages.length);
