import { mkdir, copyFile, cp } from 'node:fs/promises';

await mkdir('www', { recursive: true });
for (const file of ['index.html', 'manifest.webmanifest', 'sw.js', 'privacy.html', 'terms.html']) {
  await copyFile(file, `www/${file}`);
}
await cp('assets', 'www/assets', { recursive: true });
console.log('Prepared the standalone Honesty app and its icons for Android.');
