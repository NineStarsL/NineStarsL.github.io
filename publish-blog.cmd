@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ==================================================
echo   Nine's Diary - 一键提交并推送到 GitHub
echo ==================================================
echo.

where git >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Git，请确认已安装并加入 PATH。
    pause
    exit /b 1
)

if not defined HTTPS_PROXY if not defined HTTP_PROXY (
    for /f "delims=" %%p in ('powershell -NoProfile -Command "$r=Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue; if($r.ProxyEnable -eq 1 -and $r.ProxyServer){$s=$r.ProxyServer; if($s -notmatch '://'){$s='http://'+$s}; $s}"') do (
        set "HTTP_PROXY=%%p"
        set "HTTPS_PROXY=%%p"
        echo [已自动继承系统代理] %%p
    )
)

echo [当前变更状态]
git status --short
echo.

set "HAS_CHANGES="
for /f "delims=" %%i in ('git status --porcelain') do set "HAS_CHANGES=1"

if not defined HAS_CHANGES (
    echo 工作区没有未提交的新改动，将检查是否需要推送已有提交...
    git push --progress
    if errorlevel 1 (
        echo.
        echo [失败] 推送未完成，请查看上方提示。
    ) else (
        echo.
        echo [完成] 已与远程仓库同步。
    )
    pause
    exit /b %errorlevel%
)

set "MSG="
set /p "MSG=请输入提交说明（直接按回车将自动生成时间说明）: "
if "!MSG!"=="" (
    for /f "delims=" %%t in ('powershell -NoProfile -Command "Get-Date -Format 'yyyy-MM-dd HH:mm'"') do set "NOW=%%t"
    set "MSG=Update essays !NOW!"
)

echo.
echo [1/3] 暂存全部改动...
git add -A
if errorlevel 1 goto :fail

echo [2/3] 提交：!MSG!
git commit -m "!MSG!"
if errorlevel 1 goto :fail

echo [3/3] 推送到远程...
git push --progress
if errorlevel 1 goto :fail

echo.
echo [完成] 已成功提交并推送，GitHub Actions 将自动构建部署！
pause
exit /b 0

:fail
echo.
echo [失败] 操作中断，请查看上方错误信息。
pause
exit /b 1
