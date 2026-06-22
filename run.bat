@echo off
chcp 65001 >nul
echo ========================================
echo   作业/实验报告提交系统 启动脚本
echo ========================================
echo.

:: ---------- 配置检查 ----------
if not exist ".env" (
    echo [警告] 未检测到 .env 配置文件！
    echo.
    echo   请复制 .env.example 为 .env，并填入你的配置信息：
    echo     copy .env.example .env
    echo.
    echo   - 不配置 LLM_API_KEY 时，系统将使用内置规则引擎生成批改建议
    echo   - AI 辅助批改功能需要有效的 DeepSeek API Key
    echo.
    set /p CONTINUE="是否继续启动？(y/n): "
    if /i not "%CONTINUE%"=="y" exit /b 1
) else (
    echo [配置] 已加载 .env 文件
)

echo [启动] 正在启动应用...
echo.

python app.py

pause
