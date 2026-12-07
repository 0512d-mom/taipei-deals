# 雙北新店與優惠情報站 (Metro Taipei Picks)

純靜態前端（免後端伺服器）搭配 GitHub Actions 每日自動從公開 Google 試算表同步最新台北・新北新開幕、快閃店與限時優惠資訊，並透過 GitHub Pages 免費託管。

## 專案結構

```text
.
├── index.html                           # 響應式行動優先卡片前端（Tailwind CSS CDN）
├── data/
│   └── deals.json                       # 自動產出的優惠資料 JSON
├── scripts/
│   └── fetch_deals.py                   # Google 試算表 CSV 抓取、台灣時區日期解析與捷運站提取腳本
├── .github/
│   └── workflows/
│       ├── update-deals.yml             # 每日台灣時間 10:15 自動更新 data/deals.json 並推回 main
│       └── deploy-pages.yml             # 自動部署最新靜態網站至 GitHub Pages
└── .nojekyll                            # 停用 Jekyll 以加速 GitHub Pages 原生靜態部署
```

## 本地執行與預覽

1. **抓取試算表並更新 JSON**
   ```bash
   python scripts/fetch_deals.py
   ```
2. **啟動本地靜態伺服器預覽**
   ```bash
   python -m http.server 8000
   ```
   接著開啟瀏覽器造訪 `http://localhost:8000`。

## GitHub Pages 與自動更新啟用步驟

1. **確認 Google 試算表權限**：點擊試算表右上角「**共用**」→ 一般存取權設為「**知道連結的任何人（檢視者）**」。
2. **推送專案至 GitHub `main` 分支**。
3. 前往 GitHub 儲存庫的 **Settings → Pages**：
   - 在 **Build and deployment → Source** 選擇 **GitHub Actions**（推薦，可確保每日 10:15 機器人自動 commit 後立即重新發佈網頁；亦支援選擇 `Deploy from a branch` -> `main` / `/ (root)`）。
4. 如需立即手動同步一次資料，可前往 **Actions → 每日自動更新雙北優惠資料 → Run workflow**。
