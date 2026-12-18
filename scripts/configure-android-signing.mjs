import { appendFile, mkdir, writeFile, readFile } from 'node:fs/promises';

const names = [
  'ANDROID_KEYSTORE_BASE64',
  'ANDROID_KEYSTORE_PASSWORD',
  'ANDROID_KEY_ALIAS',
  'ANDROID_KEY_PASSWORD',
];
const values = Object.fromEntries(names.map((name) => [name, process.env[name] ?? '']));
const present = names.filter((name) => values[name].length > 0);
const outputFile = process.env.GITHUB_OUTPUT;

if (present.length === 0) {
  if (outputFile) await appendFile(outputFile, 'signed=false\n');
  console.log('No Android upload key configured; the release AAB will remain unsigned.');
  process.exit(0);
}
if (present.length !== names.length) {
  throw new Error('Android signing secrets are incomplete. Configure all four secrets or none.');
}

const keystore = Buffer.from(values.ANDROID_KEYSTORE_BASE64.replace(/\s+/g, ''), 'base64');
if (keystore.length < 1024) throw new Error('The configured Android keystore is missing or invalid.');
await mkdir('android/app', { recursive: true });
await writeFile('android/app/upload-key.jks', keystore, { mode: 0o600 });

let gradle = await readFile('android/app/build.gradle', 'utf8');
if (
  !gradle.includes("apply plugin: 'com.android.application'") ||
  !/android\s*\{/.test(gradle) ||
  !/buildTypes\s*\{\s*release\s*\{/.test(gradle)
) {
  throw new Error('Unexpected Capacitor Android Gradle template; refusing to patch an unknown build file.');
}
if (gradle.includes('honestySigningEnabled')) {
  throw new Error('Android signing configuration was already injected.');
}
gradle = gradle.replace(
  /android\s*\{/,
  "def honestySigningEnabled = true\n" +
  "def honestyStorePassword = System.getenv('ANDROID_KEYSTORE_PASSWORD')\n" +
  "def honestyKeyAlias = System.getenv('ANDROID_KEY_ALIAS')\n" +
  "def honestyKeyPassword = System.getenv('ANDROID_KEY_PASSWORD')\n\n" +
  "android {\n" +
  "    signingConfigs {\n" +
  "        release {\n" +
  "            storeFile file('upload-key.jks')\n" +
  "            storePassword honestyStorePassword\n" +
  "            keyAlias honestyKeyAlias\n" +
  "            keyPassword honestyKeyPassword\n" +
  "        }\n" +
  "    }"
);
gradle = gradle.replace(
  /(buildTypes\s*\{\s*release\s*\{)/,
  "$1\n            signingConfig signingConfigs.release"
);
await writeFile('android/app/build.gradle', gradle);
if (outputFile) await appendFile(outputFile, 'signed=true\n');
console.log('Android release signing configured. The keystore remains outside version control.');
