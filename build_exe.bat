@echo off
chcp 65001 >nul
echo === Dong goi OpenAI_Codex_Auto_Verifier.exe ===
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "OpenAI_Codex_Auto_Verifier" ^
  --icon "assets\app_icon.ico" ^
  --add-data "assets\app_icon.ico;assets" ^
  --collect-all patchright ^
  --exclude-module pandas ^
  --exclude-module numpy ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --exclude-module torch ^
  --exclude-module torchvision ^
  --exclude-module sklearn ^
  --exclude-module pyarrow ^
  --exclude-module IPython ^
  --exclude-module jupyter ^
  --exclude-module pytest ^
  --exclude-module playwright ^
  --exclude-module lxml ^
  --exclude-module sqlalchemy ^
  --exclude-module botocore ^
  --exclude-module boto3 ^
  --exclude-module sympy ^
  --exclude-module PIL ^
  gui.py

if %errorlevel% neq 0 (
  echo [LOI] Dong goi EXE that bai!
  exit /b %errorlevel%
)
echo [OK] Da tao file EXE tai: dist\OpenAI_Codex_Auto_Verifier.exe
