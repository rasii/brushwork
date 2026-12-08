@echo off
rem Opens the viewer. When the helper is set up as a Docker container (compose.yaml), makes sure it
rem is running; otherwise starts the helper in this window (close it to stop the helper).
title Brushwork helper
cd /d "%~dp0"
docker inspect brushwork >nul 2>&1
if not errorlevel 1 (
  docker start brushwork >nul
  set PORT=8777
  if exist .env for /f "tokens=1,* delims==" %%a in ('findstr /b "PORT=" .env') do set PORT=%%b
  call start "" http://127.0.0.1:%%PORT%%/
  exit /b
)
cd helper
if not exist config.json copy config.example.json config.json >nul
py -3.8 brushwork.py serve --open
if errorlevel 1 (
  echo.
  echo The helper stopped with an error. It needs Python with numpy, and ffmpeg on the PATH.
  pause
)
