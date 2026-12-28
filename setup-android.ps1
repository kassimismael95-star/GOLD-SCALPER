$ErrorActionPreference = 'Stop'

Write-Host 'Installing Capacitor runtime and Android platform packages...'
npm install '@capacitor/core@^7' '@capacitor/android@^7'
if ($LASTEXITCODE -ne 0) { throw 'Capacitor runtime installation failed.' }

npm install --save-dev '@capacitor/cli@^7'
if ($LASTEXITCODE -ne 0) { throw 'Capacitor CLI installation failed.' }

Write-Host 'Building the existing GOLD MOBILE EA frontend...'
npm run build
if ($LASTEXITCODE -ne 0) { throw 'The existing web frontend build failed.' }

if (-not (Test-Path 'android')) {
    Write-Host 'Creating the Android project for the first time...'
    npx cap add android
    if ($LASTEXITCODE -ne 0) { throw 'Capacitor could not create the Android project.' }
}

Write-Host 'Synchronizing the bundled web application into Android...'
npx cap sync android
if ($LASTEXITCODE -ne 0) { throw 'Capacitor Android synchronization failed.' }

Write-Host ''
Write-Host 'Android source project is ready. Open it with:'
Write-Host '  npx cap open android'
Write-Host 'Generate a signed APK in Android Studio, then copy it to:'
Write-Host '  public\download\GoldScalperAI.apk'
