@echo off
chcp 65001 >nul
title UTMN parser - sbor za god
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ============================================================
echo  Сбор публикаций о ТюмГУ за год (региональные источники + РИА Новости).
echo  НЕ закрывайте это окно до завершения (около 11-12 часов).
echo  Если окно закрылось - просто запустите этот файл снова:
echo  сбор продолжится с места остановки.
echo ============================================================
echo.
".venv\Scripts\python.exe" -m utmn_parser run --extended --stage all %*
echo.
echo Готово. Датасет: data\articles.jsonl   Отчёт: reports\report.md
if not defined NOPAUSE pause
