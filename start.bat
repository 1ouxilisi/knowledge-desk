@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [setup] First run: creating .venv and installing dependencies.
  echo [setup] This takes a few minutes and needs network.
  where uv >nul 2>nul
  if errorlevel 1 (
    python -m venv .venv || goto :fail
    .venv\Scripts\python.exe -m pip install -U pip || goto :fail
    .venv\Scripts\python.exe -m pip install -r backend\requirements.txt "torch==2.6.0" "sentence-transformers>=3.0" || goto :fail
  ) else (
    uv venv .venv --python 3.12 || goto :fail
    uv pip install --python .venv\Scripts\python.exe -r backend\requirements.txt "torch==2.6.0" "sentence-transformers>=3.0" || goto :fail
  )
)

rem Models live next to the code so a re-clone does not download them again.
rem Xet stalls behind the mirror; disable it and use plain HTTP.
set HF_ENDPOINT=https://hf-mirror.com
set HF_HOME=%CD%\.hf
set HF_HUB_DISABLE_XET=1
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
set HF_HUB_ETAG_TIMEOUT=5
set RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5
set RAG_EMBEDDING_CACHE=%CD%\.hf
set RAG_CROSS_RERANK=1
set PORT=7860

rem Once the reranker weights are on disk, stay offline: an online HEAD check
rem against the mirror can otherwise stall startup for minutes.
for /d %%D in (".hf\hub\models--BAAI--bge-reranker-base\snapshots\*") do (
  if exist "%%D\model.safetensors" set HF_HUB_OFFLINE=1
)
if defined HF_HUB_OFFLINE echo [run] Models cached, offline mode.
if not defined HF_HUB_OFFLINE echo [run] First run: downloading models, keep the network up.

echo [run] http://127.0.0.1:7860
start "" powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 150;$i++){try{Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:7860/api/health' -TimeoutSec 2 | Out-Null; Start-Process 'http://127.0.0.1:7860'; break}catch{}; Start-Sleep -Seconds 2}"
pushd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 7860
popd
goto :eof

:fail
echo.
echo [error] Setup failed. Check that Python 3.10+ or uv is installed and the network is up.
pause
