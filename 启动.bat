@echo off
chcp 65001 >nul
title 微博超话发帖控制台

rem ===== 进入本脚本所在目录 =====
cd /d "%~dp0"

rem ===== 检查 Python =====
where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 Python，请安装 Python 3.10+ 并勾选 "Add to PATH"。
    pause
    exit /b 1
)

rem ===== 检查依赖，缺了自动装 =====
python -c "import flask, dotenv, requests, PIL, playwright" 2>nul
if errorlevel 1 (
    echo [首次运行] 正在安装依赖，请稍候...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
    rem 浏览器引擎首次使用还需：python -m playwright install chromium
)

rem ===== 启动 Web 控制台（默认端口 5000，自动打开浏览器）=====
echo.
echo  启动中，浏览器将自动打开控制台
echo  地址： http://127.0.0.1:5000   （Ctrl+C 退出）
echo.
python webui.py %*
pause
