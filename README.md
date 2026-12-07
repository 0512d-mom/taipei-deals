# 雙北新店與優惠情報站 (Metro Taipei Picks · AI Patrol)

結合「**路線 A：Google 試算表策展同步**」與「**路線 B：全網自動海巡＋Gemini 2.5 Flash 結構化清洗**」的雙管線純靜態情報網站，透過 GitHub Actions 自動更新並部署至 GitHub Pages。

## 專案結構

```text
.
├── index.html                           # 響應式前端（Promise.allSettled 多源合併去重、壽星次分類與事前準備提醒框）
├── .env.example                         # Gemini API 金鑰設定範本（複製為 .env 使用，.env 已被 .gitignore 排除）
├── requirements.txt                     # Python 相依套件 (google-genai, requests, beautifulsoup4, python-dotenv, pydantic)
├── data/
│   ├── deals.json                       # 路線 A：公開 Google 試算表同步產出
│   ├── patrol_deals.json                # 路線 B：每日 PTT 省錢板熱門情報＋近 48 小時新聞海巡（保留最新 30 筆）
│   └── birthday_deals.json              # 路線 B：當月／下月雙北壽星餐廳優惠懶人包（35～60 筆）
├── scripts/
│   ├── fetch_deals.py                   # Google 試算表 CSV／超連結抓取、三態日期與捷運站解析
│   └── patrol_scraper.py                # 全網海巡爬蟲＋Gemini API (gemini-2.5-flash) JSON Structured Output 清洗
└── .github/
    └── workflows/
        ├── update-deals.yml             # 每日台灣時間 06:45 執行 fetch_deals.py 與 patrol_scraper.py --mode daily
        ├── update-birthday.yml          # 每月 1、25 號台灣時間 06:15 執行 patrol_scraper.py --mode birthday
        └── deploy-pages.yml             # 推送至 main 時自動部署至 GitHub Pages
```

## 本機開發與實測步驟

1. **安裝相依套件**
   ```bash
   pip install -r requirements.txt
   ```
2. **設定本機 `.env` 金鑰**（已由 `.gitignore` 嚴格排除，不會推送到 GitHub）
   將 `.env.example` 複製為 `.env`，並填入您的 Gemini API 金鑰：
   ```env
   GEMINI_API_KEY=您的真實金鑰
   ```
3. **執行資料更新**
   ```bash
   python scripts/fetch_deals.py
   python scripts/patrol_scraper.py --mode daily
   python scripts/patrol_scraper.py --mode birthday
   ```
4. **本地預覽**
   ```bash
   python -m http.server 8765
   ```

## GitHub Actions 金鑰設定（Repository Secrets）

前往 GitHub 儲存庫 **Settings → Secrets and variables → Actions → New repository secret**：
- **Name**：`GEMINI_API_KEY`
- **Secret**：貼上您的 Gemini API Key
