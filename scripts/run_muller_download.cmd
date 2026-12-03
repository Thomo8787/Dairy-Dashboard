@echo off
rem Windows Task Scheduler runs this at 07:00, 10:00, and 19:00 UK, and wakes this PC if it is asleep.
rem The log is kept beside the downloaded CSVs.
cd /d "%~dp0.."
if not exist "data\Muller_Milk_Collections_Monthly" mkdir "data\Muller_Milk_Collections_Monthly"
echo ===== %date% %time% ===== >> "data\Muller_Milk_Collections_Monthly\download.log"
".venv\Scripts\python.exe" scripts\muller_download.py --headless >> "data\Muller_Milk_Collections_Monthly\download.log" 2>&1
