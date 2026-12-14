# NIT TOOLS — Video Downloader (Render / Railway Ready)

## របៀបដាក់ដំណើរការលើ Render ឬ Railway
1. បង្កើត Repository ថ្មីលើ **GitHub** រួច Upload ឯកសារទាំងអស់ក្នុងថត `nit_tools_web` នេះចូល។
2. **សម្រាប់ Render.com:**
   - ចូល Render -> **New +** -> **Web Service** -> ជ្រើសរើស GitHub repo របស់អ្នក។
   - Runtime នឹងរកឃើញ **Docker** ស្វ័យប្រវត្តិ (ដោយសារមាន `Dockerfile` និង `render.yaml`) -> ចុច **Create Web Service**។
3. **សម្រាប់ Railway.app:**
   - ចូល Railway -> **New Project** -> **Deploy from GitHub repo**។
   - Railway នឹងប្រើ `Dockerfile` ដើម្បីដំឡើង Python + FFmpeg + Gunicorn ស្វ័យប្រវត្តិ រួចចូល Settings -> **Generate Domain** ដើម្បីយកតំណវេបសាយប្រើ។

## របៀបដំណើរការលើ Windows (Local)
- ចុចពីរដងលើ `start_nit_tools.bat` ឬវាយ `pip install -r requirements.txt && python app.py`។
