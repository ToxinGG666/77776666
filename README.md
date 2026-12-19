# WeatherPulse

以 **FastAPI + Jinja2 + HTMX + Neon Postgres** 打造的 **BYOK（Bring Your Own Key）全球即時天氣與預報查詢站**，專為 **GitHub Private Repo → Vercel** 零設定部署設計。

## 特色

- **BYOK 安全設計**：使用者的 OpenWeatherMap API Key 僅存於瀏覽器 `sessionStorage`（可選勾選記於 `localStorage`），每次查詢透過 `X-API-Key` HTTP Header 轉發；後端不儲存、不寫入 Log、不在錯誤訊息中回顯。
- **Neon Postgres 快取與分享**：
  - `weather_cache`：10 分鐘公開查詢快取，省下重複呼叫外部 API 額度。
  - `weather_snapshots`：產生 30 天有效的 `/s/{uuid}` 公開唯讀分享連結（訪客免 API Key）。
- **優雅降級**：本機尚未設定 `DATABASE_URL` 時，仍可正常開啟首頁並即時查天氣。
- **模組化第三方 API**：外部 API 客戶端獨立於 `app/services/weather_client.py`，未來可輕鬆替換成其他第三方服務。

---

## 本機啟動（Windows PowerShell）

```powershell
# 1. 建立並啟用虛擬環境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安裝依賴（含測試套件）
pip install -e ".[dev]"

# 3. （選填）建立 .env 並填入 Neon DATABASE_URL
Copy-Item .env.example .env

# 4. 執行測試
pytest

# 5. 啟動開發伺服器
uvicorn app.main:app --reload
```

開啟 `http://127.0.0.1:8000` 即可使用，健康檢查位址為 `http://127.0.0.1:8000/api/health`。

---

## 上傳至 GitHub（Private Repo）

1. 在 GitHub 建立一個 **Private** Repository（不要勾選自動產生 README / `.gitignore`）。
2. 在專案根目錄確認 `.env` 和 `.venv/` 沒有出現在 `git status` 中（`.gitignore` 已預設排除）。
3. 推送程式碼：

```powershell
git remote add origin https://github.com/<你的帳號>/<repo名稱>.git
git branch -M main
git push -u origin main
```

---

## 部署至 Vercel + Neon Postgres

1. 登入 Vercel → **Add New → Project** → 匯入剛剛的 GitHub Private Repo。
2. Vercel 會自動偵測 `pyproject.toml` 與 `app/main.py`（`[tool.vercel] entrypoint = "app.main:app"`），直接點 **Deploy**。
3. 進入該專案的 **Storage / Marketplace** → 新增 **Neon Postgres** 並連結到專案（Vercel 會自動注入 `DATABASE_URL`；若手動設定請使用 **Pooled connection string**）。
4. 初始化資料表（二選一）：
   - **本機執行**：在 `.env` 填入 Neon 的 `DATABASE_URL_UNPOOLED`（或 `DATABASE_URL`），執行：
     ```powershell
     python scripts/init_db.py
     ```
   - **Neon SQL Editor**：直接貼上 `app/db.py` 中的 `SCHEMA_SQL` 並執行。
5. 重新觸發一次 Vercel Deploy（或推送任意 commit），打開 `https://<你的專案>.vercel.app/api/health`，看到 `"database": "connected"` 即部署完成。

---

## 專案結構

```text
├── app/
│   ├── main.py                # FastAPI 實例 `app` 與路由
│   ├── config.py              # 環境變數設定（pydantic-settings）
│   ├── db.py                  # Neon Postgres 連線與快取/快照 CRUD
│   ├── services/
│   │   └── weather_client.py  # OpenWeatherMap 非同步客戶端
│   ├── templates/             # Jinja2 頁面與 HTMX 片段
│   └── static/                # CSS 與前端 JS（BYOK key 管理）
├── scripts/
│   └── init_db.py             # Neon 資料表初始化腳本
├── tests/
│   └── test_app.py            # pytest 測試
├── .env.example
├── pyproject.toml
└── vercel.json
```
