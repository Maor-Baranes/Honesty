$ErrorActionPreference = "Stop"

$keytool = Get-Command keytool -ErrorAction SilentlyContinue
if (-not $keytool) {
    throw "Java keytool was not found. Install a JDK and ensure keytool is available in PATH."
}

$directory = Join-Path $env:USERPROFILE ".honesty"
$keystore = Join-Path $directory "android-upload-key.jks"
New-Item -ItemType Directory -Path $directory -Force | Out-Null

if (Test-Path $keystore) {
    throw "An upload keystore already exists at $keystore. It will not be overwritten."
}

Write-Host "Create the permanent Honesty upload key."
Write-Host "Choose a strong keystore password and store it in a password manager."
Write-Host "When asked for the key password, press Enter to reuse the keystore password."

$keyArgs = @(
    "-genkeypair",
    "-v",
    "-keystore", $keystore,
    "-alias", "honesty-upload",
    "-keyalg", "RSA",
    "-keysize", "2048",
    "-validity", "10000",
    "-dname", "CN=Honesty Upload, O=Honesty, C=IL"
)
& $keytool.Source @keyArgs

if ($LASTEXITCODE -ne 0) {
    throw "Key generation failed. No GitHub secrets were changed."
}

$bytes = [System.IO.File]::ReadAllBytes($keystore)
$base64 = [Convert]::ToBase64String($bytes)
Set-Clipboard -Value $base64

Write-Host ""
Write-Host "Upload keystore created outside the repository:"
Write-Host $keystore
Write-Host "Its Base64 value has been copied to the clipboard."
Write-Host "Add that value and the two passwords to GitHub Actions secrets."
Write-Host "Keep the keystore file and passwords backed up. Do not send them in chat."
