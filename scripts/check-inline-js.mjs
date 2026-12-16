import { readFileSync } from "node:fs";

const files = ["index.html", "Honesty.html"];
const contents = files.map((file) => readFileSync(file, "utf8"));
if (contents[0] !== contents[1]) {
  throw new Error("index.html and Honesty.html must remain identical.");
}

for (const file of files) {
  const html = readFileSync(file, "utf8");
  const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)];
  if (!scripts.length) throw new Error("No inline scripts found in " + file);
  for (let i = 0; i < scripts.length; i += 1) {
    const source = scripts[i][1].trim();
    if (!source) continue;
    try {
      new Function(source);
    } catch (error) {
      console.error("JavaScript syntax error in " + file + ", script " + (i + 1) + ":");
      throw error;
    }
  }
}
console.log("Frontend JavaScript syntax is valid; HTML entrypoints are identical.");
