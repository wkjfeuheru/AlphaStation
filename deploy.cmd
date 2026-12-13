@echo off
python "%~dp0scripts\ops\deploy_ui.py" %*
if errorlevel 1 (
    echo Deployment failed.
    pause
    exit /b 1
)
