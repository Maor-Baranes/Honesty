import { access, mkdir, writeFile } from 'node:fs/promises';
import { deflateSync } from 'node:zlib';

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return (crc ^ 0xffffffff) >>> 0;
}
function pngChunk(type, data) {
  const body = Buffer.concat([Buffer.from(type), data]);
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc32(body), 8 + data.length);
  return out;
}
function roundedRectContains(x, y, size, radius) {
  const cx = Math.max(radius, Math.min(size - radius, x));
  const cy = Math.max(radius, Math.min(size - radius, y));
  return (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2;
}
function makeIcon(size) {
  const rows = Buffer.alloc((size * 4 + 1) * size);
  const radius = size * 0.225;
  for (let y = 0; y < size; y += 1) {
    const row = y * (size * 4 + 1);
    for (let x = 0; x < size; x += 1) {
      const px = x + 0.5, py = y + 0.5;
      const left = px >= size * 0.285 && px <= size * 0.405;
      const right = px >= size * 0.595 && px <= size * 0.715;
      const cross = py >= size * 0.435 && py <= size * 0.565 && px >= size * 0.285 && px <= size * 0.715;
      const white = left || right || cross;
      const offset = row + 1 + x * 4;
      rows[offset] = white ? 255 : 240;
      rows[offset + 1] = white ? 255 : 100;
      rows[offset + 2] = white ? 255 : 0;
      rows[offset + 3] = roundedRectContains(px, py, size, radius) ? 255 : 0;
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0); header.writeUInt32BE(size, 4);
  header[8] = 8; header[9] = 6;
  return Buffer.concat([
    Buffer.from([137,80,78,71,13,10,26,10]),
    pngChunk('IHDR', header), pngChunk('IDAT', deflateSync(rows, { level: 9 })), pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

let androidProjectAvailable = false;
try {
  await access('android/app/src/main/res');
  androidProjectAvailable = true;
} catch {
  // The Pages job and first Android setup pass only need web icons.
}
if (androidProjectAvailable) {
const densities = { mdpi: 48, hdpi: 72, xhdpi: 96, xxhdpi: 144, xxxhdpi: 192 };
for (const [density, size] of Object.entries(densities)) {
  const dir = `android/app/src/main/res/mipmap-${density}`;
  await mkdir(dir, { recursive: true });
  await writeFile(`${dir}/ic_launcher.png`, makeIcon(size));
  await writeFile(`${dir}/ic_launcher_round.png`, makeIcon(size));
}
await mkdir('android/app/src/main/res/mipmap-anydpi-v26', { recursive: true });
await mkdir('android/app/src/main/res/drawable', { recursive: true });
await mkdir('android/app/src/main/res/values', { recursive: true });
const adaptive = `<?xml version="1.0" encoding="utf-8"?>\n<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n    <background android:drawable="@color/ic_launcher_background" />\n    <foreground android:drawable="@drawable/ic_launcher_foreground" />\n</adaptive-icon>\n`;
await writeFile('android/app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml', adaptive);
await writeFile('android/app/src/main/res/mipmap-anydpi-v26/ic_launcher_round.xml', adaptive);
await writeFile('android/app/src/main/res/values/ic_launcher_background.xml', `<?xml version="1.0" encoding="utf-8"?>\n<resources><color name="ic_launcher_background">#F06400</color></resources>\n`);
await writeFile('android/app/src/main/res/drawable/ic_launcher_foreground.xml', `<?xml version="1.0" encoding="utf-8"?>\n<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">\n    <path android:fillColor="#FFFFFFFF" android:pathData="M34,27h12v22h16V27h12v54H62V61H46v20H34z" />\n</vector>\n`);
}

await mkdir('assets', { recursive: true });
await writeFile('assets/icon-192.png', makeIcon(192));
await writeFile('assets/icon-512.png', makeIcon(512));
console.log('Generated Honesty launcher and web app icons.');
