@echo off
chcp 65001 >nul
echo.
echo =========================================================
echo                  RAASID ^| راصد
echo    المنظومة الإلكترونية لفحص التشابه النصي والاقتباس العلمي
echo            Admin Account Recovery Tool
echo =========================================================
echo.

python reset_admin.py %*

echo.
pause
