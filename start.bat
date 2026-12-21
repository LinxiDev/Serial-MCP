@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run

where uv >nul 2>nul
if errorlevel 1 (
  echo [serial-mcp] Python environment not found.
  echo [serial-mcp] Please install uv first: https://docs.astral.sh/uv/
  echo [serial-mcp] Then run: uv sync
  pause
  exit /b 1
)

echo [serial-mcp] First run: installing dependencies with uv sync ...
uv sync
if errorlevel 1 (
  echo [serial-mcp] uv sync failed. Check network or README.md.
  pause
  exit /b 1
)

:run
rem launch.py 会自动复用上一级 opencode.jsonc（兼容 opencode.json）中 SerialMCP 的 X-API-Key
".venv\Scripts\python.exe" launch.py --open %*
if errorlevel 1 pause
endlocal
