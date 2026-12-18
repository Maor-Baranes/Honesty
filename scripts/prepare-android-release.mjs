import { appendFile, mkdir, writeFile, readFile } from 'node:fs/promises';

const patch = async (path, replacements) => {
  let content = await readFile(path, 'utf8');
  for (const [pattern, replacement, label] of replacements) {
    if (!pattern.test(content)) throw new Error('Could not safely apply Android release setting: ' + label);
    content = content.replace(pattern, replacement);
  }
  await writeFile(path, content);
};

await patch('android/variables.gradle', [
  [/compileSdkVersion\s*=\s*(?:35|36)\b/, 'compileSdkVersion = 36', 'compile SDK 36'],
  [/targetSdkVersion\s*=\s*(?:35|36)\b/, 'targetSdkVersion = 36', 'target SDK 36'],
]);
await patch('android/build.gradle', [
  [/classpath\s+'com\.android\.tools\.build:gradle:(?:8\.7\.2|8\.10\.1)'/, "classpath 'com.android.tools.build:gradle:8.10.1'", 'Android Gradle Plugin 8.10.1'],
]);
await patch('android/gradle/wrapper/gradle-wrapper.properties', [
  [/gradle-8\.11\.1-all\.zip/, 'gradle-8.11.1-all.zip', 'Gradle 8.11.1 compatibility'],
]);
await patch('android/app/build.gradle', [
  [/versionCode\s+(?:1|Integer\.parseInt\(System\.getenv\('ANDROID_VERSION_CODE'\)\s*\?:\s*'1'\))/, "versionCode Integer.parseInt(System.getenv('ANDROID_VERSION_CODE') ?: '1')", 'monotonic Android version code'],
  [/versionName\s+"(?:1\.0|1\.0\.0)"/, 'versionName "1.0.0"', 'Android version name'],
]);

// The app stores authentication state in WebView storage. Never include it in
// Android cloud backup or device-to-device transfer, and require HTTPS for
// all network traffic.
const manifestPath = 'android/app/src/main/AndroidManifest.xml';
let manifest = await readFile(manifestPath, 'utf8');
const setAttribute = (tag, name, value) => {
  const escaped = name.replace(/[.*+?^${}()|[\\]\\]/g, '\\await patch('android/app/build.gradle', [
  [/versionCode\s+(?:1|Integer\.parseInt\(System\.getenv\('ANDROID_VERSION_CODE'\)\s*\?:\s*'1'\))/, "versionCode Integer.parseInt(System.getenv('ANDROID_VERSION_CODE') ?: '1')", 'monotonic Android version code'],
  [/versionName\s+"(?:1\.0|1\.0\.0)"/, 'versionName "1.0.0"', 'Android version name'],
]);');
  const pattern = new RegExp('\\s' + escaped + '\\s*=\\s*"[^"]*"');
  if (pattern.test(tag)) return tag.replace(pattern, ' ' + name + '="' + value + '"');
  return tag.replace(/\\s*\\/>$/, ' ' + name + '="' + value + '" />')
    .replace(/\\s*>$/, ' ' + name + '="' + value + '">');
};
const applicationMatch = manifest.match(/<application\\b[^>]*>/s);
if (!applicationMatch) throw new Error('Android manifest is missing its application element.');
let applicationTag = applicationMatch[0];
applicationTag = setAttribute(applicationTag, 'android:allowBackup', 'false');
applicationTag = setAttribute(applicationTag, 'android:fullBackupContent', 'false');
applicationTag = setAttribute(applicationTag, 'android:dataExtractionRules', '@xml/data_extraction_rules');
applicationTag = setAttribute(applicationTag, 'android:usesCleartextTraffic', 'false');
manifest = manifest.replace(applicationMatch[0], applicationTag);

const activityMatch = manifest.match(/<activity\\b(?=[^>]*android:name="\\.MainActivity")[^>]*>/s);
if (!activityMatch) throw new Error('Android manifest is missing the Capacitor MainActivity.');
manifest = manifest.replace(
  activityMatch[0],
  setAttribute(activityMatch[0], 'android:windowSoftInputMode', 'adjustResize')
);
if (!/android:name="android\\.permission\\.INTERNET"/.test(manifest)) {
  throw new Error('Android manifest is missing INTERNET permission.');
}
if (/android:usesCleartextTraffic="true"/.test(manifest)) {
  throw new Error('Cleartext network traffic must remain disabled.');
}
await writeFile(manifestPath, manifest);
await mkdir('android/app/src/main/res/xml', { recursive: true });
await writeFile(
  'android/app/src/main/res/xml/data_extraction_rules.xml',
  `<?xml version="1.0" encoding="utf-8"?>
<data-extraction-rules>
    <cloud-backup>
        <exclude domain="root" path="." />
        <exclude domain="file" path="." />
        <exclude domain="database" path="." />
        <exclude domain="sharedpref" path="." />
        <exclude domain="external" path="." />
    </cloud-backup>
    <device-transfer>
        <exclude domain="root" path="." />
        <exclude domain="file" path="." />
        <exclude domain="database" path="." />
        <exclude domain="sharedpref" path="." />
        <exclude domain="external" path="." />
    </device-transfer>
</data-extraction-rules>
`
);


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
  console.log('Android 16 release configuration prepared. No upload key configured; AAB remains unsigned.');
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
  if (!gradle.includes('signingConfig signingConfigs.release')) {
    throw new Error('Existing Android signing setup is incomplete; refusing to overwrite it.');
  }
} else {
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
}
if (outputFile) await appendFile(outputFile, 'signed=true\n');
console.log('Android 16 release configuration and upload-key signing are ready. The keystore remains outside version control.');
