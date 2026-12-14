@echo off
title NIT TOOLS - Video Downloader Server
echo Installing / Updating dependencies...
pip install -r requirements.txt
echo Starting NIT TOOLS on http://127.0.0.1:5000 ...
start http://127.0.0.1:5000
python app.py
pause
