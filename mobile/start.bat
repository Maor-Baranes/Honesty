@echo off
cd /d %~dp0
where node >nul 2>nul
if errorlevel 1 (echo Node.js LTS is required. Install it from https://nodejs.org/& pause & exit /b 1)
if not exist node_modules call npm install
npx expo start
