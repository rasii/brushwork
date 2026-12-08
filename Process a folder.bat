@echo off
rem Drag a video or a folder onto this file to analyse and prep it ahead of time (e.g. overnight).
rem With the Docker container (and AUTO=1) new videos are processed by themselves anyway.
title Brushwork - processing
if "%~1"=="" (
  echo Drag a video or a folder of videos onto this file.
  pause
  exit /b
)
docker inspect -f "{{.State.Running}}" brushwork 2>nul | findstr true >nul
if not errorlevel 1 (
  docker exec brushwork python3 brushwork.py process "%~1"
) else (
  cd /d "%~dp0helper"
  py -3.8 brushwork.py process "%~1"
)
echo.
echo Done.
pause
