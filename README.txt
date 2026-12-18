NIT Download Web (Railway / Render Ready)
==========================================

1. ដាក់ Logo ផ្ទាល់ខ្លួនរបស់អ្នក
   - យករូប logo.png របស់អ្នកដាក់ជំនួសក្នុង:
     public/logo.png

2. Deploy លើ Railway (ងាយបំផុត & មាន FFmpeg ស្វ័យប្រវត្តិ)
   - Upload ឯកសារទាំងអស់ក្នុង Folder នេះឡើង GitHub Repository របស់អ្នក។
   - ចូល Railway > New Project > Deploy from GitHub repo > ជ្រើស Repo នោះ។
   - Railway នឹងអាន nixpacks.toml (ដំឡើង Python 3.11 + FFmpeg) និង Procfile ដោយស្វ័យប្រវត្តិ។
   - ចូល Settings > Networking > ចុច Generate Domain ដើម្បីទទួលបាន Link https://...

3. រក្សាទុកចូល Photos ទូរស័ព្ទ & Add to Home Screen
   - ពេលទាញយកគ្រប់ 100% នឹងមានប៊ូតុង "រក្សាទុកចូល Photos" (ប្រើ Web Share API លើ iPhone/Android):
     * iPhone (Safari): ចុច "រក្សាទុកចូល Photos" > ជ្រើស "Save Video" → ចូល Apple Photos ផ្ទាល់!
     * Android (Chrome): ចុច "ទាញយកចូលទូរស័ព្ទ" ឬ "រក្សាទុកចូល Photos" → ចូល Gallery / Downloads។
   - ចុច Add to Home Screen លើ Safari / Chrome → ចេញរូប public/logo.png និងឈ្មោះ NIT Download ស្អាត!
