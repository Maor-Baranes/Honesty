@echo off
setlocal
cd /d "%~dp0"
where node >nul 2>nul || (echo Install Node.js 22 or newer first: https://nodejs.org/ & pause & exit /b 1)
if not exist node_modules call npm install
if not exist android\gradlew.bat (
  call npm run android:add
  if errorlevel 1 (echo Could not create the Android project.& pause & exit /b 1)
)
call npm run android:sync
if errorlevel 1 (echo Could not prepare the Android app.& pause & exit /b 1)
cd android
call gradlew.bat assembleDebug
if errorlevel 1 (echo Android build failed.& pause & exit /b 1)
cd ..
if not exist output mkdir output
copy /Y android\app\build\outputs\apk\debug\app-debug.apk output\Honesty-debug.apk >nul
echo.
echo APK created: output\Honesty-debug.apk
pause
