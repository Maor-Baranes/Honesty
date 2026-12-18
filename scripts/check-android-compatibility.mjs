import { access, readFile } from 'node:fs/promises';

const fail = (message) => {
  console.error('Android compatibility check failed: ' + message);
  process.exit(1);
};
const read = async (path) => {
  try { return await readFile(path, 'utf8'); }
  catch { fail('Missing required Android file: ' + path); }
};
const exists = async (path) => {
  try { await access(path); return true; } catch { return false; }
};

const config = JSON.parse(await read('capacitor.config.json'));
const manifest = await read('android/app/src/main/AndroidManifest.xml');
const gradle = await read('android/app/build.gradle');
const variables = await read('android/variables.gradle');
const extractionRules = await read('android/app/src/main/res/xml/data_extraction_rules.xml');

if (!config.appId || !gradle.includes('applicationId "' + config.appId + '"')) {
  fail('Capacitor appId and Android applicationId do not match.');
}
if (!/compileSdkVersion\s*=\s*36\b/.test(variables) ||
    !/targetSdkVersion\s*=\s*36\b/.test(variables)) {
  fail('Android compileSdk and targetSdk must both be 36.');
}
if (!/android:name="android\.permission\.INTERNET"/.test(manifest)) {
  fail('The INTERNET permission is missing.');
}
for (const [attribute, value] of [
  ['android:allowBackup', 'false'],
  ['android:fullBackupContent', 'false'],
  ['android:dataExtractionRules', '@xml/data_extraction_rules'],
  ['android:usesCleartextTraffic', 'false'],
]) {
  if (!manifest.includes(attribute + '="' + value + '"')) {
    fail(attribute + ' must be ' + value + '.');
  }
}
if (!/android:name="\.MainActivity"[^>]*android:exported="true"/s.test(manifest) &&
    !/android:exported="true"[^>]*android:name="\.MainActivity"/s.test(manifest)) {
  fail('The launcher activity must be explicitly exported.');
}
if (!/android:windowSoftInputMode="adjustResize"/.test(manifest)) {
  fail('The launcher activity must resize around the on-screen keyboard.');
}
if (!/android:name="android\.intent\.action\.MAIN"/.test(manifest) ||
    !/android:name="android\.intent\.category\.LAUNCHER"/.test(manifest)) {
  fail('The launcher intent filter is missing.');
}
for (const section of ['cloud-backup', 'device-transfer']) {
  const start = extractionRules.indexOf('<' + section + '>');
  const end = extractionRules.indexOf('</' + section + '>');
  if (start < 0 || end < 0 ||
      !extractionRules.slice(start, end).includes('domain="root" path="."')) {
    fail('Android ' + section + ' rules must exclude app data.');
  }
}
for (const path of [
  'android/app/src/main/assets/public/index.html',
  'android/app/src/main/assets/public/sw.js',
  'android/app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml',
  'android/app/src/main/assets/public/privacy.html',
  'android/app/src/main/assets/public/terms.html',
]) {
  if (!(await exists(path))) fail('Missing generated app resource: ' + path);
}
console.log('Android compatibility and privacy checks passed: HTTPS-only, no app-data backup, keyboard-safe launcher, SDK 36, and bundled app assets.');
