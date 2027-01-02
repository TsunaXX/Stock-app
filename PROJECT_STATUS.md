# Stock-app 專案狀態

## 2027-01-03 已部署 Google Cloud Run（`asia-east1`）期交所轉發代理並完成實測

- GCP 專案：`stock-app-taifex-proxy`（`951737317798`）；Cloud Run 區域：`asia-east1`（台灣彰化機房）；服務名稱：`taifex-proxy`；Revision：`taifex-proxy-00001-5mc`（100% 流量）；規格：`--allow-unauthenticated --min-instances=0 --max-instances=2 --memory=256Mi --cpu=1 --timeout=30`。
- 服務網址：`https://taifex-proxy-951737317798.asia-east1.run.app`
- **實測結果（2027-01-03 台灣時間）**：
  - `GET /v1/DailyMarketReportFut` 第 1 次：`HTTP 200`｜`X-Cache: MISS`｜**2,170 筆**（`1.62s`）
  - `GET /v1/DailyMarketReportFut` 第 2 次：`HTTP 200`｜`X-Cache: HIT`｜**2,170 筆**（`0.42s`）
  - `GET /v1/SingleStockFuturesMargining`：`HTTP 200`｜`X-Cache: MISS`｜**300 筆**（`0.44s`）
  - `GET /v1/SingleStockFuturesETFMargining`：`HTTP 200`｜`X-Cache: MISS`｜**27 筆**（`0.43s`）
  - `GET /v1/IndexFuturesAndOptionsMargining`：`HTTP 200`｜`X-Cache: MISS`｜**31 筆**（`0.39s`）
  - `POST /v1/DailyMarketReportFut`：`HTTP 405`（`{"error": "Method Not Allowed"}`）
  - `GET /v1/Unknown`：`HTTP 404`（`{"error": "Not Found"}`）
  - 備註：Google Cloud Run 前端（GFE）預設保留 `/healthz` 路徑而直接回傳 Google 404 HTML（屬平台正常行為，不影響 4 個 `/v1/*` API 端點；容器內 `GET /healthz` 仍通過單元測試）。
- **前置設定紀錄**：已依使用者明確授權連結帳單帳戶（使用 Google Cloud 抵免額）、啟用 `run.googleapis.com`／`cloudbuild.googleapis.com`／`artifactregistry.googleapis.com`，並授予預設建置服務帳號 `951737317798-compute@developer.gserviceaccount.com` 最小必要角色 `roles/cloudbuild.builds.builder`。
- **狀態**：Cloud Run 正式上線並通過 4 端點與快取實測；待人工於 Streamlit Cloud 後台 Secrets 設定 `taifex_openapi_proxy_url = "https://taifex-proxy-951737317798.asia-east1.run.app"` 並驗收期貨戰略室（本機快照同步腳本保留作為零費用備援）。

## 2027-01-03 改採零費用本機台灣 IP 快照同步（`--skip-unchanged` 與 PowerShell 排程腳本）

- 功能程式基準 `2e7c03c`；基準 `main` `de304ae`（PR #229 合併後）；功能分支 `feat/local-taifex-snapshot-sync`（已合併刪除）。未更動 `app.py`、任何 `inspect.getsource` 策略指紋函式、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料。
- **決策**：使用者選擇不綁卡、完全零費用方案，暫緩 Google Cloud Run 部署；已建立之空 GCP 專案 `stock-app-taifex-proxy`（`951737317798`）未連結帳單帳戶亦未啟用任何收費 API，維持閒置零費用狀態。
- **變更內容**：
  1. `scripts/update_taifex_snapshot.py`：新增 `--skip-unchanged` 旗標與 `_load_existing_endpoints()`，若 4 個端點資料與既有快照一致則略過重寫（保留 `fetched_at`，避免假日無意義提交）。
  2. `scripts/sync_taifex_snapshot_local.ps1`：新增 Windows PowerShell 5.1 本機同步腳本，有異動時僅提交並推送 `data/taifex_openapi_snapshot.json.gz`（支援 `-CreatePR`；檔頭含平日 `17:30` `schtasks /Create` 排程範例）。
  3. `.github/workflows/update-taifex-snapshot.yml`：同步加上 `--skip-unchanged`。
  4. `tests/test_futures_table_price_stream_fixes.py`：新增 `test_update_taifex_snapshot_skip_unchanged`。
- **驗證紀錄**：
  - 本機：`python -m py_compile`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）、PowerShell 語法檢查（`PS1 SYNTAX OK`）、`pytest -q tests/test_futures_table_price_stream_fixes.py`（**13 passed in 43.77s**）。
  - 實機台灣 IP `python scripts/update_taifex_snapshot.py --skip-unchanged`：4 個端點全數正常抓回（300 / 27 / 31 / 2170 筆）並輸出 `no data changes; keeping existing snapshot`。
  - [PR #230](https://github.com/TsunaXX/Stock-app/pull/230) 已以 merge commit 合併至 `main` `7bcb499`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53328027098) Python 3.12（`9m23s`）、Python 3.14（`8m18s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53327994966/job/165151723017)（`6s`）全數通過。
- **狀態**：已合併至 `main`（`7bcb499`）；待使用者依需要於 Windows 工作排程器註冊 `scripts/sync_taifex_snapshot_local.ps1`（或手動執行更新）。

## 2027-01-03 新增 Google Cloud Run（`asia-east1`）期交所轉發代理（已合併／暫緩部署）

- 功能程式基準 `af4ba1f`；基準 `main` `bf3cbd2`（PR #228 合併後狀態提交）；功能分支 `feat/taifex-cloud-run-proxy`（已合併刪除）。嚴格未更動 `app.py`、任何 `inspect.getsource` 策略指紋函式、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料。
- **背景**：Cloudflare Worker（`taifex-proxy.w7653059.workers.dev`）於海外節點呼叫 `openapi.taifex.com.tw` 時仍遭期交所 WAF 回傳 HTTP 403，僅台灣節點可回 200；改建立部署於 Google Cloud Run 台灣彰化機房（`asia-east1`）的極簡轉發代理。
- **變更內容**：
  1. **`cloud-run/taifex-proxy/`**：新增 `main.py`、`requirements.txt`（鎖定 `flask==3.1.0`、`gunicorn==23.0.0`、`requests==2.34.2`、`curl_cffi==0.16.0`）、`Dockerfile`（`python:3.12-slim`、`gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 4 --timeout 30 main:app`）、`.dockerignore` 與 `README.md`（含 `asia-east1` 部署指令、驗證與 Streamlit Secrets 設定說明）。
     - 僅允許 `GET`（其餘 `405`）；提供 `GET /healthz`（`200 {"status": "ok"}`）；白名單僅開放 `/v1/DailyMarketReportFut`、`/v1/SingleStockFuturesMargining`、`/v1/SingleStockFuturesETFMargining`、`/v1/IndexFuturesAndOptionsMargining`（其餘 `404`）。
     - 先以 `requests` 抓取（精簡標頭 + `Referer: https://openapi.taifex.com.tw/`，`timeout=(5, 15)`），遇非 200 或例外自動 fallback 至 `curl_cffi`（`impersonate='chrome'`，僅帶精簡 `Accept`／`Accept-Language`，不覆寫 `User-Agent`）。驗證非空 JSON list 後才回傳 `application/json`，記憶體內快取 60 秒（僅快取 200 有效回應，不快取錯誤，附 `X-Cache: HIT/MISS`）。無 `flask` 環境（如根專案 CI）自動回退純標準庫 WSGI 共用相同路由邏輯。
  2. **測試（`tests/test_taifex_cloud_run_proxy.py`）**：以 mock 驗證 `/healthz` 200、非 GET 405、非白名單 404、白名單首次 `MISS`／60 秒內 `HIT`／逾時重新抓取、`requests` 403／逾時自動切換 `curl_cffi` 且失敗不快取、空陣列或非 list 回應拒絕快取。
- **驗證紀錄**：
  - 本機：`python -m py_compile cloud-run/taifex-proxy/main.py tests/test_taifex_cloud_run_proxy.py`、`ruff check cloud-run/taifex-proxy/main.py tests/test_taifex_cloud_run_proxy.py --select=E9,F63,F7,F82`（`All checks passed!`）、`pytest -q tests/test_taifex_cloud_run_proxy.py`（**13 passed in 0.30s**）。
  - [PR #229](https://github.com/TsunaXX/Stock-app/pull/229) 已以 merge commit 合併至 `main` `de304ae`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53324194808) Python 3.12（`11m12s`）、Python 3.14（`8m46s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53324171329/job/165139565185)（`7s`）全數通過。
- **狀態**：已合併至 `main`（`de304ae`）；本機已安裝 `gcloud` `596.0.2` 並建立空專案 `stock-app-taifex-proxy`（`951737317798`），但因使用者改採零費用本機快照更新方案，**暫緩連結帳單與部署**（未產生任何費用）。

## 2027-01-02 部署期交所 Cloudflare Worker 轉發代理、串接快取、統一抓取時間與修復 LOG 異常

- 功能程式基準 `2559bf6`；基準 `main` `886b03d`（PR #227 合併後狀態提交）；功能分支 `feat/taifex-worker-proxy-and-log-fixes`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`、`get_operation_model_version`）、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料。
- **變更內容**：
  1. **Cloudflare Worker 轉發代理（`cloudflare-worker/taifex-proxy/`）**：新增 `wrangler.toml`、`src/index.js` 與 `.gitignore`（排除 `.wrangler/`）；僅允許 `GET`（其餘 `405 Method Not Allowed`），轉發至 `https://openapi.taifex.com.tw`，搭配 `caches.default` 與 `cf: { cacheTtl: 60, cacheEverything: true }`（僅快取 2xx 回應、附加 `X-Cache: HIT/MISS`）。已部署至 `https://taifex-proxy.w7653059.workers.dev`（Version `bde05af3-6852-4bb0-a629-14de75c132c3`）。
     - 實測 4 個端點皆回傳 HTTP 200 有效 JSON（`DailyMarketReportFut` 2,170 筆、`SingleStockFuturesMargining` 300 筆、`SingleStockFuturesETFMargining` 27 筆、`IndexFuturesAndOptionsMargining` 31 筆），`POST` 回傳 `405`；免費 `*.workers.dev` 子網域下連續兩次請求 `X-Cache` 皆為 `MISS`（保留 `cf: { cacheTtl: 60, cacheEverything: true }`）。
  2. **Streamlit 串接 `taifex_openapi_proxy_url` 與 60 秒快取（`app.py`）**：新增 `TAIFEX_OFFICIAL_BASE`、`get_taifex_base_url()`、`_build_taifex_endpoint_url()` 與 `@st.cache_data(ttl=60, show_spinner=False)` `_fetch_taifex_json_cached()`（`try/except` 置於快取外層，錯誤絕不快取）。`_fetch_taifex_openapi_json` 依序為：設定代理 → 直連官方（60s 快取） → `curl_cffi` 精簡標頭 → 內建官方備援快照。
  3. **統一備援快照「抓取時間」格式（`app.py`）**：新增 `_format_taifex_snapshot_time()`，複用既有 `parse_strategy_data_time()` 轉為台灣時間 `%Y/%m/%d %H:%M:%S`（`2027-01-02T22:11:51+08:00` → `2027/01/02 22:11:51`），空值／無法解析提供安全 fallback；僅調整 `render_futures_strategy_room` 之 `抓取時間`。
  4. **修復 Streamlit Cloud LOG 異常（`app.py`）**：`snapshot_ts` 改用 `parsed_ts.floor('us').tz_localize(None).to_pydatetime()` 消除 `UserWarning: Discarding nonzero nanoseconds in conversion`；`fetch_opening_overseas_signals` 的 `yf.download` 由 `period='5d'` 改為 `period='7d'` 修復假期／週末 `NQ=F`／`YM=F` 空資料（實測分別回傳 1,419／1,423 筆）。另 `localhost:8501/healthz connection refused` 發生於 `Uvicorn server started on :::8501` 之前，屬 Streamlit Cloud 冷啟動正常探針行為。
- **測試與驗證**：
  - 擴充 `tests/test_futures_table_price_stream_fixes.py`（新增 `test_taifex_proxy_url_caching_format_and_log_fixes`）。
  - 本機：`python -m py_compile`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）、`pytest` 相關套件 **32 passed in 66.56s**。
  - [PR #228](https://github.com/TsunaXX/Stock-app/pull/228) 已以 merge commit 合併至 `main` `4e8e8e9`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53315298868) Python 3.12（`10m17s`）、Python 3.14（`9m18s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53315282251/job/165111342265)（`6s`）全數通過。
- **狀態**：Worker 已部署且實測通過；PR #228 已合併至 `main`（`4e8e8e9`）；待人工於 Streamlit Cloud 後台 Secrets 設定 `taifex_openapi_proxy_url = "https://taifex-proxy.w7653059.workers.dev"` 並進行線上實機驗收。

## 2027-01-02 加入期交所 OpenAPI 官方備援快照與精簡 `curl_cffi` 標頭（解決雲端 HTTP 403）

- 功能程式基準 `286db04`；基準 `main` `bd288a2`（PR #226 合併後狀態提交）；功能分支 `fix/taifex-openapi-snapshot-fallback`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`、`get_operation_model_version`）、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料。
- **根因**：PR #226 部署後，Streamlit Cloud 美國機房 IP 仍遭 `openapi.taifex.com.tw` 的 Cloudflare 攔截，連同 `curl_cffi` 回傳 `HTTP 403`（且原實作對 `curl_cffi` 覆寫 `User-Agent`／`If-Modified-Since`，破壞其原生 TLS/HTTP2 指紋）。
- **變更內容**：
  1. **官方備援快照腳本與資料（`scripts/update_taifex_snapshot.py`、`data/taifex_openapi_snapshot.json.gz`）**：新增純標準庫抓取腳本（支援 `--allow-blocked` 遇封鎖時保留既有快照並正常結束）與壓縮快照（**62,619 bytes**，涵蓋 `SingleStockFuturesMargining` 300 筆、`SingleStockFuturesETFMargining` 27 筆、`IndexFuturesAndOptionsMargining` 31 筆、`DailyMarketReportFut` 2,170 筆）。
  2. **期交所 OpenAPI 四層讀取機制（`app.py:_load_taifex_openapi_snapshot`、`_fetch_taifex_openapi_json`）**：① `requests` 移除 `If-Modified-Since`／`Cache-Control`／`_=` 查詢參數；② `curl_cffi` 僅帶精簡 `Accept`／`Accept-Language`（不覆寫 `User-Agent`），依序嘗試 `chrome`／`safari`；③ 支援選用 `TAIFEX_OPENAPI_PROXY_URL`（或 `st.secrets['taifex_openapi_proxy_url']`）；④ 若上述皆受阻，自動回退至 `data/taifex_openapi_snapshot.json.gz` 並透過 `status_out` 回報來源與 `fetched_at`。
  3. **狀態透傳與畫面說明（`app.py:fetch_futures_strategy_universe`、`render_futures_strategy_room`）**：透傳 `snapshot_fallback`／`snapshot_fetched_at`／`snapshot_live_error`，啟用備援快照時於期貨戰略室顯示清晰說明（不含重複 403 警告）；既有的 `merge_futures_official_snapshot` 仍會保留 Google Sheet 上更新的 `saved_universe` 資料。
  4. **自動同步工作流程（`.github/workflows/update-taifex-snapshot.yml`）**：排程週一至週五 `12:35 UTC`（台灣時間 `20:35`）及支援 `workflow_dispatch`，遇更新自動推送 `chore/auto-update-taifex-snapshot` 並建立／更新 PR（使用 `--allow-blocked`）。
- **測試與驗證**：
  - 擴充 `tests/test_futures_table_price_stream_fixes.py`（`test_taifex_openapi_helper_clean_headers_and_cffi_fallback`），驗證精簡 `curl_cffi` 標頭、雙重 403 自動回退備援快照與 4 個端點快照完整性。
  - 本機：`python -m py_compile`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）、`pytest` 相關套件（**27 passed in 60.46s**）。
  - [PR #227](https://github.com/TsunaXX/Stock-app/pull/227) 已以 merge commit 合併至 `main` `239e82e`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53308851242) Python 3.12（`9m33s`）、Python 3.14（`8m37s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53308827058/job/165091132091)（`5s`）全數通過。
- **狀態**：已合併至 `main`（`239e82e`）；正式部署與線上實機驗收：待部署／待驗收。

## 2027-01-02 修復期交所行情與保證金讀取異常、休市顯示 60 分 K 趨勢與計畫類型／週期去重配色

- 功能程式基準 `18529c5`；基準 `main` `aeb3c80`（PR #225 合併後狀態提交）；功能分支 `fix/taifex-closed60m-and-plan-type-style`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`、`get_operation_model_version`）、`index_policy.json` 或歷史交易資料。
- **變更內容**：
  1. **期交所 OpenAPI 行情與保證金讀取修正（`app.py`）**：新增共用 `_fetch_taifex_openapi_json(endpoint)`，統一使用正確 `https://openapi.taifex.com.tw/` `Referer`、瀏覽器 `User-Agent`、兩次重試與 `(5, 15)` 逾時，並在 `requests` 受阻（如 Cloudflare 403／逾時）時自動改用 `curl_cffi`（`impersonate='chrome'`）備援；移除 `fetch_futures_strategy_universe` 誤植之重複 `tpex.org.tw` `Referer`；`fetch_taifex_index_margin_map`、`fetch_futures_list`、`sync_taifex_margin`、`fetch_ssf_margin_info` 同步改用此共用 helper（保留 AST 隔離測試回退）。
  2. **指數操作計畫休市顯示 60 分 K 趨勢與參考點位（`app.py`）**：`calculate_operation_snapshot` 在休市時若尚無 60 分 K 快取，首輪以 `wait=True` 同步補載一次 `TMF` 歷史分 K，並將最近完成 60 分 K 標記 `closed_reference=True` 供畫面顯示（`index_timeframe_specs` 排除 `closed_reference`，絕不建立休市模型訊號或交易）；`render_hourly_index_plan` 改顯示 `完成 K 棒 ...（休市參考）`、`休市參考（開盤後恢復即時追蹤）` 及對應點位卡片與說明。
  3. **歷史明細去重與全站計畫類型／項目統一週期格式及配色（`app.py`、`daily_review.py`）**：`_model_history_overview` 在 `計畫類型` 存在時移除重複的 `週期` 欄（精簡與完整檢視同步）；`_model_display_value` 與 `_model_display_frame` 統一將 `計畫類型`／`週期`／`項目`／`計畫` 欄的 `短波5分K`→`5M`（`#38bdf8`）、`日線／15分K`→`15M`（`#c084fc`）、`日線／60分K`→`60M`（`#fb923c`）並加粗（非指數類型如 `股票當沖` 保持原樣）；`daily_review.py:render_review` 同步於明細顯示時轉換與上色 `項目` 欄（保留 `review()` 回傳資料不變）。
- **測試與驗證**：
  - 新增／擴充：`tests/test_futures_table_price_stream_fixes.py`（`test_taifex_openapi_helper_clean_headers_and_cffi_fallback`）、`tests/test_index_background.py`（`test_closed_market_shows_historical_60m_reference_without_model_spec`）、`tests/test_index_ig8_rt.py`（擴充 `test_timeframe_colors_and_uncapped_ui_contract`）。
  - 本機：`py_compile`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）；`pytest` 相關套件既有 66 項與 3 項新增／擴充回歸測試及 `test_model_display_frame_keeps_blank_cells_arrow_compatible` 全數通過。
  - [PR #226](https://github.com/TsunaXX/Stock-app/pull/226) 已以 merge commit 合併至 `main` `e417d26`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53304859761) Python 3.12（`9m22s`）、Python 3.14（`8m51s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53304841145/job/165078614817)（`8s`）全數通過。
- **狀態**：已合併至 `main`（`e417d26`）；正式部署與線上實機驗收：待部署／待驗收。

## 2027-01-01 修復開啟記錄新交易 `TypeError` 與股市行事曆 ISM 重複顯示

- 功能程式基準 `a09d6e3`；基準 `main` `a4eb87b`（PR #224 合併後狀態提交）；功能分支 `fix/ig8-expiry-typeerror-and-ism-dup`（已合併刪除）。未更動 `operation_model_samples` 或任何 `inspect.getsource` 策略指紋函式、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json` 或歷史交易資料。
- **根因**：
  1. **開啟「記錄新交易」時出現 `背景錯誤:TypeError`**：`app.py:index_timeframe_specs`（IG8）將 15M／60M 的 `spec['到期時間']` 設為含 `+08:00` 時區之 ISO 字串（`locked['bar_end']`）；但 `operation_model_samples` 內 `source < pd.Timestamp(spec['到期時間'])` 會拿 naive 台北時間 `source` 與 tz-aware `Timestamp` 直接比較而拋出 `TypeError`。
  2. **2027 年股市行事曆重複出現 `美國 ISM 製造業指數（23:00）`**：`app.py:fetch_bls_cpi_events` 在官方 BLS 排程抓空時誤將備援呼叫寫成 `_tradingview_macro_events(year, "ism_manufacturing")`，而非 `_merge_macro_events(fallback_events, official_events)`。
- **變更內容**：
  - `app.py`（`index_timeframe_specs`）：保留 `窗口到期時間` 與 `基準K棒時間` 不變，將 15M／60M 的 `到期時間` 統一轉為 naive 台北時間 ISO 字串（比照選擇權 `app.py:27157`），免動 `operation_model_samples` 以維持既有策略指紋。
  - `app.py`（`fetch_bls_cpi_events`）：修正回傳為 `_merge_macro_events(fallback_events, official_events)`（與 `fetch_bls_ppi_events` 一致）。
  - `app.py`（`network_event_dict`）：於股市行事曆建立月曆字典時加上 `(event_date, title.strip())` 去重防呆。
  - 測試：`tests/test_index_ig8_rt.py` 新增 `test_ig8_expiry_is_naive_tw_and_compatible_with_operation_model_samples`；`tests/test_calendar_ppi.py` 新增 `test_cpi_2027_fallback_requests_cpi_not_ism`。
- **驗證紀錄**：
  - 本機：`python -m py_compile app.py tests/test_index_ig8_rt.py tests/test_calendar_ppi.py`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）；`pytest` 既有 36 項全數通過；補齊 fixture 後 `test_ig8_expiry_is_naive_tw_and_compatible_with_operation_model_samples`（`1 passed`）與 `tests/test_calendar_ppi.py`（`5 passed`）皆通過。
  - [PR #225](https://github.com/TsunaXX/Stock-app/pull/225) 已以 merge commit 合併至 `main` `432e4bf`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53016391739) Python 3.12（`12m33s`）、Python 3.14（`8m13s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53016372900/job/164158453706)（`6s`）全數通過。
- **狀態**：已合併至 `main`（`432e4bf`）；正式部署與線上實機驗收：待部署／待驗收。

## 2027-01-01 補齊 2027 年離線休市表並細化指數操作計畫「等待最新串流」診斷原因

- 功能程式基準 `8d6de7d`；基準 `main` `83866f8`（PR #223 合併後狀態提交）；功能分支 `fix/2027-holidays-and-stream-diag`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json` 或歷史交易資料。
- **背景與查證**：以 `2027-01-01 01:52 +08:00` 實測日期與盤別邏輯（`is_market_closed_func(2026-12-31)=False`、`is_market_closed_func(2027-01-01)=True`、`model_market_open` 夜盤=`True`、`get_futures_trading_date=2027-01-04`、`get_near_month_futures_settlement=2027-01-20`），跨年度本身未讓夜盤誤判休市；但 `get_holidays()` 原僅內建 2025／2026 年，2027 年須依賴 TWSE 線上請求，且 `render_active_operation_plan` 僅顯示籠統的「等待最新串流或更新時段」，無法在線上直接區分 7 種觸發條件。
- **變更內容**：
  - `app.py`（`get_holidays`）：依 TWSE `holidaySchedule?queryYear=116` 官方資料補齊 2027 年內建國定休市表（含元旦、封關日、春節、228、清明、勞動、端午、中秋、教師節、國慶、光復、行憲、元旦補假）。
  - `app.py`（`index_operation_snapshot`）：細分 7 種 `stale_reason`（`背景首輪更新中`、`非期貨交易時段`、`連線／背景未就緒`、`背景休市待機`、`背景錯誤:<類型>`、`尚無微台即時串流`、`報價間隔 N 秒`），保留原 `fresh`／`trade_state`／`short_wave_permission` 行為不變。
  - `app.py`（`render_active_operation_plan`）：在 `timer_text` 異常提示後方附上 `stale_reason` 與 `最近檢查 HH:MM:SS`（保留 `等待最新串流` 子字串以相容既有測試）。
  - `tests/test_index_background.py`：擴充 `test_index_operation_snapshot_allows_two_second_clock_skew` 斷言 `stale_reason`，並新增 `test_2027_holidays_and_new_year_night_session_open`。
- **驗證紀錄**：
  - 本機：`python -m py_compile app.py tests/test_index_background.py`、`ruff check app.py tests/test_index_background.py --select=E9,F63,F7,F82`（`All checks passed!`）、`python -m pytest -q --basetemp ... tests/test_index_background.py tests/test_index_card_refresh.py`（**22 passed in 61.43s**）。
  - [PR #224](https://github.com/TsunaXX/Stock-app/pull/224) 已以 merge commit 合併至 `main` `1022ad9`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53013655505) Python 3.12（`8m49s`）、Python 3.14（`7m23s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53013633693/job/164149318969)（`9s`）全數通過。
- **狀態**：已合併至 `main`（`1022ad9`）；正式部署後請回報新顯示之括號診斷原因與 `最近檢查` 時間。

## 2027-01-01 修復指數操作計畫時鐘偏移誤判「等待最新串流」

- 功能程式基準 `7ca5d36`（補齊跨日測試基準 `89841c4`）；基準 `main` `50af706`（PR #222 合併後）；功能分支 `fix/index-snapshot-clock-skew`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式、`short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json` 或歷史交易資料。
- **根因**：`monitoring.snapshot`、`fresh_strategy_stream_quote`、`operation_model_samples` 等全站串流新鮮度檢查皆統一允許 `-2 <= age <= 30` 秒（容許交易所／券商串流與雲端主機間最多 2 秒時鐘偏移），唯獨 `app.py:index_operation_snapshot` 遺漏對齊仍寫死 `0 <= age <= 30`。當 Shioaji 報價時間略快於 Streamlit Cloud 容器時鐘（`-2 <= age < 0`）時，側邊欄顯示 `🟢 行情正常` 且模型收單正常，但指數操作計畫 UI 會被翻成 `fresh=False` 並鎖在「等待最新串流」。
- **變更內容**：
  - `app.py`（`index_operation_snapshot`）：將 `not 0 <= age <= 30` 對齊為 `not -2 <= age <= 30`。
  - `tests/test_index_background.py`：新增參數化回歸測試 `test_index_operation_snapshot_allows_two_second_clock_skew`（驗證 `+1.5s`、`-1.5s` 維持 `fresh=True`，`-3.0s` 與 `+31.0s` 仍轉為 `等待最新串流`）。
  - `tests/test_streamlit_stability.py`（`89841c4`）：將 `test_strategy_histories_lru_and_superseded_opening_cleanup` 的 `date.today()` 改為 `pd.Timestamp.now(tz="Asia/Taipei").date()`，修復跨午夜時 UTC 與台北日期不一致導致的 CI 失敗。
- **驗證紀錄**：
  - 本機：`python -m py_compile app.py tests/test_index_background.py tests/test_streamlit_stability.py`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）、`tests/test_index_background.py`（**20 passed**；另 `test_index_card_refresh.py`、`test_index_ig7.py`、`test_index_ig8_rt.py` 33 項全過）。
  - [PR #223](https://github.com/TsunaXX/Stock-app/pull/223) 已以 merge commit 合併至 `main` `528dae7`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/53008618140) Python 3.12（`7m38s`）、Python 3.14（`7m45s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/53008612338/job/164132538697)（`6s`）全數通過。
- **狀態**：已合併至 `main`（`528dae7`）；正式部署與線上畫面實機驗收：待部署／待驗收。

## 2026-12-31 指數操作計畫介面統一、移除多週期風控卡控與週期文字配色

- 基準 `main` `fd9f518`（PR #221 合併後狀態提交）。本機修改尚未提交／推送。未更動 `short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json` 或歷史交易資料。
- **變更內容**：
  1. **統一 5M／15M／60M 樣式與卡片去重（`app.py`）**：以短波當沖（5 分 K）為標準，統一 60 分 K 標題列右側方向標籤（`偏多觀察`／`偏空觀察`／`等待盤中動能`）、紅漲綠跌配色（進場／目標 `#40c4ff` 標＋紅綠值、停損 `#ffc107`、風報比 `#40c4ff`／`#ffc107`）與 `即時狀態：` 列；保留 15M／60M 的 `等待觸價`、`即時突破`、`已鎖定進場` 等 IG8 狀態卡片，並去除 15M 標題與下方狀態膠囊重複字樣；`render_hourly_index_plan` 在 `rt_info` 存在時略過重複的 `60 分 K 模型｜...` 說明列。保留 `resolve_main_index_plan_display` 原回傳契約以相容既有 IG6／IG8 測試。
  2. **移除多週期風控與留倉設定並取消模擬進場卡控（`app.py`）**：移除 `⚙️ 多週期風控與留倉設定` expander；`render_operation_plan` 與 `record_operation_models` 停用 `max_loss_ntd`、`total_max_lots`、`counter_trend_mode` 濾除及 `allow_60m_overnight` 跨盤阻擋；決策資訊帶在未卡控時顯示 `模擬口數`（`不卡控`）。既有 `index_rt.py`、`get_index_rt_settings`／`persist_index_rt_settings` 保留以相容既有單元測試。
  3. **週期文字配色同步（`app.py`）**：新增共用 `INDEX_TIMEFRAME_COLORS`（`5M`: `#38bdf8`、`15M`: `#c084fc`、`60M`: `#fb923c`），套用至 `style_index_recent_trades`（「最近五筆模型交易」）與 `_model_display_frame`（「交易損益室－模型勝率追蹤」歷史明細之 `週期` 欄）。
- **驗證紀錄**：
  - `python -m py_compile app.py tests/test_index_ig7.py tests/test_index_ig8_rt.py` 通過；`ruff check app.py tests/test_index_ig7.py tests/test_index_ig8_rt.py --select=E9,F63,F7,F82` 顯示 `All checks passed!`。
  - `pytest --basetemp ... tests/test_index_ig6.py tests/test_index_ig7.py tests/test_index_ig8_rt.py tests/test_model_tracking_ui_cards.py`：首輪 58 passed, 1 failed（新測試漏傳 `pd`）；補齊後重跑 `test_timeframe_colors_and_uncapped_ui_contract` 通過（1 passed）。
- **狀態**：本機修改待提交／推送與實機畫面驗收。

## 2026-12-31 指數操作計畫 IG8（15分K／60分K 即時可交易化）

- 功能程式基準 `9effe71`（`index_policy.json` `revision: 8`／`IG8-3f9a4920`，與原 `IG7-bb7c16f9` 完全隔離）；基準 `main` `fdf5b42`；功能分支 `feat/index-ig8-15m-60m-rt`。未更動 `short_wave_v4.py`、`stock_day.py`、`futures_day.py`、`google_apps_script.gs`（第 21 版）、其他戰略室邏輯、自動更新時間機制與所有 `inspect.getsource` 策略指紋函式（`PROTECTED CHANGED: []`）。
- **變更內容**：
  - `index_policy.json`／`index_policy.py`：保留既有 `IG1`–`IG7` 參數不變，新增 27 個 `rt_*` 參數與 `rt_rules`、`rt_15m`、`rt_60m`、`rt_chase_limit_points`、`rt_floor`（同時限定 `revision >= 8` 與 `即時鎖定`）。
  - `index_rt.py`（新增純標準庫模組）：實作 15M／60M 開 K 整數基準鎖定、60M 寬幅 `回測限價`（逾 1.5 ATR 掛前 K 50%／區間內費波位）、15M 盤整濾網（ATR15／EMA15 斜率／VWAP 穿越次數）、以 `更新批號` 去重之連續 N 次更新站穩＋次級 K 棒收盤確認、固定滑價與 `min(risk/3, fixed_cap)` 滑價超限失效、同 K 棒禁翻單（跨方向）＋K 棒冷卻、動態口數與總口數上限、`逆大週期警示`＋`濾除逆勢單` 開關、15M 日夜盤尾盤禁開（`13:30`／`04:45`）與強制平倉（`13:40`／`04:55`）、60M 跨盤留倉開關、結算日（`12:30` 禁開）與重大數據（`CPI`／`非農`／`FOMC` 前 60 分鐘禁開）、嚴格 `指數操作計畫` 篩選隔離及失效原因歸檔。
  - `model_tracking.py`：實作單向不可逆 `執行階段`、單筆觸及停損 `即時硬停損`、15M 1R／第一費波保本＋5 分結構收緊與 60M 階梯移動保利（1R→保本、1.5R→0.5R、2R→1.0R＋15 分結構／費波推進）、出場原因（`即時硬停損`／`移動保利`／`達標停利`／`跨盤平倉`）、SQLite 層同 K 鎖定與冷卻、`performance()` 輸出 `週期 × 策略版本` 並排除 `訊號失效` 於勝率分母；每根 K 棒寫入獨立 `到期時間` 與 `重擬有效期=True`，維持既有 `V1.2` `plan-v2`／`execution-v2` 與 Apps Script v21 相容。
  - `app.py`：`index_operation_snapshot` 於主執行緒讀取 `get_index_rt_settings()`、結算日與非阻塞 `_collect_cached_macro_events()`；`record_operation_models` 將相同 `更新批號` 壓印至整批所有 `成交證據`；`index_timeframe_specs` 同步把 `即時鎖定`、`費波價位清單`、`第一費波目標距離` 寫入 `條件快照`；`render_hourly_index_plan` 升級為與 5M／15M 一致之獨立追蹤卡片（`確切觸發價（MIT）`／`回測限價（MIT）`、保利卡、五格決策資訊帶與 `60M 1小時窗口` 倒數、`<700px` 兩欄手機版 CSS，移除 `尚未確認成交`）；`resolve_main_index_plan_display` 鎖定 IG8 基準不漂移；新增 `⚙️ 多週期風控與留倉設定`（經 `index_rt_settings` 本機與跨裝置偏好同步）；`style_index_recent_trades` 擴充為 `週期`（`5M`/`15M`/`60M`）、`實際R倍數`、`出場原因`；模型勝率追蹤室新增 `週期` 篩選、`指數分週期 × 版本績效對照` 與 `訊號失效歸檔（不計入勝率分母）`。
  - 測試與文件：更新 `tests/test_index_ig7.py`（凍結 `IG7_POLICY` `IG7-bb7c16f9` 與同步最近五筆欄位斷言），新增 `tests/test_index_ig8_rt.py`（涵蓋規格書 §6 全部 5 項驗收清單），同步更新 `docs/MAINTENANCE_REFERENCE.md`。
- **本機驗證**：
  - `python3 -m py_compile app.py index_policy.py index_rt.py model_tracking.py tests/test_index_ig7.py tests/test_index_ig8_rt.py` 通過；`ruff check *.py tests --select=E9,F63,F7,F82` 顯示 `All checks passed!`；`node tests/model_daily.cjs` 通過（`202612 完成 1`）。
  - 純標準庫 `pytest`（`test_index_ig8_rt.py`、`test_alert_sound_and_recent_format.py`、`test_stock_signal_help.py`、`test_stock_sd8_review.py`、`test_stock_futures_ui_sync.py`）：`23 passed, 6 skipped`。
  - 暫存 venv（`/tmp/test_venv_stock`，未安裝 `yfinance`）：既有指數與追蹤相關套件 **357 passed**，修正 `test_index_ig8_rt.py` 夾具鍵名後 `tests/test_index_ig8_rt.py` **10/10 passed**。
  - 首輪 CI（[run 52954483517](https://github.com/TsunaXX/Stock-app/actions/runs/52954483517)）Python 3.12 通過 `1297` 項，僅 2 項舊測試斷言預期改版前標籤 `'觀察進場區'`；於 `8d8c117` 同步更新 `tests/test_core_calculations.py` 與 `tests/test_market_automation.py` 為 `'確切觸發價（MIT）'`。
  - [PR #221](https://github.com/TsunaXX/Stock-app/pull/221) 已以 merge commit 合併至 `main` `18e9e0c`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52956040011) Python 3.12（`1299 passed in 643.57s`，job `11m21s`）、Python 3.14（`1299 passed in 469.02s`，job `8m25s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/52956033616/job/163957131616)（`7s`）全數通過。
- **狀態**：已合併至 `main`（`18e9e0c`）；正式發布、執行／安裝版本：未知／未核對；正式環境部署與盤中實機驗收（防重整覆寫、防同 K 翻單、滑價過濾、60M 卡片同步、版本隔離、`<700px` 手機版）：待部署／待驗收。

## 2026-12-31 股票名單自動更新（補齊 6907 雅特力-KY）與期貨名單快取連動刷新

- 基準 `main` `73aadc1`（PR #217 合併後狀態提交）；功能分支 `feat/auto-update-stock-futures-lists`。未更動策略邏輯、策略指紋函式（`get_model_rules_version`／`get_operation_model_version`）、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料。
- **根因**：快速查詢原僅讀取靜態 `stock_names.csv`（`@st.cache_resource`），未納入 2026/01/29 上櫃之 `6907 雅特力-KY` 等新上市櫃標的，且無自動更新機制；期貨名單（`fetch_futures_list`／`fetch_futures_strategy_universe`）原已透過期交所 OpenAPI 即時抓取（`ttl=300`），但期貨戰略室手動「重新抓期交所清單」未同步清除 `fetch_futures_list` 快取與 `st.session_state.futures_list`。
- **變更內容**：
  - `stock_names.csv`：立即補齊 `6907,雅特力-KY`（保留 UTF-8 BOM 與 CRLF 格式）。
  - `scripts/update_stock_names.py`：純標準庫腳本，從 TWSE OpenAPI（`t187ap03_L`、`t187ap47_L`、`STOCK_DAY_ALL`）與 TPEx OpenAPI（`mopsfin_t187ap03_O`、`tpex_mainboard_quotes`，沿用 `certs/twca_cyber_ssl_2023.pem` 僅放寬 `VERIFY_X509_STRICT`）合併最新上市櫃股票與 ETF，保留既有權證／歷史代號，總筆數低於 1000 時拒絕寫入，採原子替換。
  - `.github/workflows/update-stock-names.yml`：排程週一至週五 `12:30 UTC`（台灣時間 `20:30`）及支援 `workflow_dispatch` 手動觸發，有異動時自動提交更新 `stock_names.csv` 至 `main`。
  - `app.py`（保留 `load_local_stock_names` 原簽章與 AST 相容性）：新增 `fetch_latest_official_stock_names`（24 小時本機快取 `stock_names_live_cache.json`、last-known-good fallback）與 `get_latest_stock_names`／`_merge_stock_name_maps`（同名優先 4 碼股票），接線至 `build_stock_search_options`（透過 `globals().get` 保留獨立 AST 測試相容）與費波圖快速查詢；期貨戰略室 `refresh_official` 同步清除 `fetch_futures_list` 快取與 `st.session_state.futures_list`。
  - `.gitignore`：加入 `stock_names_live_cache.json`。
  - `tests/test_stock_names_update.py`：新增 6 項純標準庫回歸測試（`6907` 存在性、合併保留權證、過濾無效代號、同名 4 碼優先、`build_stock_search_options` 接線、`load_local_stock_names` 契約）。
- **測試與驗證**：本機完成 `py_compile`、`ruff check --select=E9,F63,F7,F82`（`All checks passed!`）、`tests/test_stock_names_update.py`（6/6 通過）與既有 `test_streamlit_stability.py` 兩項 AST 契約驗證通過。首輪 CI 因既有 `tests/test_shioaji_limit_quotes.py` 兩項硬編 `2026-12-30` 測試未固定 `datetime.now()` 在台灣時間跨日後失敗，於 `c57dd76` 補齊固定後全數通過。[PR #218](https://github.com/TsunaXX/Stock-app/pull/218) 已合併至 `main` `ef3201a`（`build-and-test 3.12` `8m19s`、`3.14` `9m25s`、`mirror` `6s` 全過）。首次手動觸發 [Update Stock Names](https://github.com/TsunaXX/Stock-app/actions/runs/52880821898) 成功抓取 TWSE／TPEx 官方名單（新增 **188 筆**、更名 **71 筆**、總計 **47,926 筆**，含 `6907：雅特力-KY`），但直推 `main` 遭分支保護阻擋（需 2 個 required status checks），後續修正 `.github/workflows/update-stock-names.yml` 改為推至 `chore/auto-update-stock-names` 並自動建立／更新 PR。
- **狀態**：PR #218 已合併至 `main`；workflow PR 模式待合併與正式觸發；正式環境部署與實機快速查詢驗收：待部署／待驗收。

## 2026-12-30 連動個股期貨表對齊、期貨舊快取覆蓋收盤價修復、縮減全市場串流訂閱與 `futures_strategy_editor_revision` 初始化

- 功能程式基準 `85a5ca3`（補齊測試 fixture `6ae1b9e`），基準 `main` `b912bdb`（PR #216 合併後狀態提交）；功能分支 `fix/futures-table-price-stream-rev`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`／`get_operation_model_version`）、`stock_day.py`、`futures_day.py`、`model_tracking.py`、`index_policy.json`、`google_apps_script.gs` 或歷史交易資料（`PROTECTED CHANGED: []`）。
- **1. 股票戰略室「個股期貨(含小型)」表與「精簡主表」比照期貨戰略室（`app.py`）**：
  - 抽出頂層共用 `_get_futures_display_columns(enhanced_layer, compact_table, in_settlement_window, include_ignore)` 與 `_build_futures_column_config(frame, include_ignore)`，讓「期貨戰略室」（主表／獨立計算，保留薄包裝 `futures_column_config` 相容既有檢核）與「個股期貨(含小型)」（排除 `忽略` 欄）完全共用同一套欄位順序（補齊 `交易時段`、`未平倉量`、`量倉比`、`所需保證金`、`維持保證金`、`觸發條件` 等）、結算窗格插位與欄位格式／欄寬／`help` 說明。
  - `stock_strategy_compact_table` 透過 `_stock_strategy_compact_table_value` 保留收合設定面板前的狀態，即時同步套用至 `render_stock_pool_futures_section(..., compact_table=stock_compact_table)`。
- **2. 修復期貨戰略室成交價異常（防舊快取／過期報價覆蓋當日官方收盤價，`app.py`）**：
  - 新增 `_parse_futures_date` 與 `_is_futures_quote_fresh_for_row`（區分有夜盤商品與僅日盤商品如小型南電期貨；僅日盤商品絕不於 `15:00` 滾入次日，官方收盤日公布後同日盤中／前日快取與 `<08:45` 報價皆不得覆蓋官方收盤價）。
  - `render_futures_strategy_room` 於官方資料日期切換（`official_date_changed`）時同步清除 `futures_strategy_live_cache`、`futures_strategy_live_time`、`futures_strategy_rank_cache`、`futures_strategy_rank_time`，並逐筆剪除失效項目納入持久化（`stale_cache_pruned`）；套用與寫回 `rank_cache`／`live_cache` 前皆逐筆驗證新鮮度，`futures_strategy_live_time` 僅於 `updated_count > 0` 更新。
  - `get_stream_quotes` 在盤後休市時對跨日殘留報價及早於日盤收盤截止時間（期選 `13:45`／股指 `13:30`）之舊串流報價觸發受 30 秒節流保護之 snapshot fallback，並於 `snapshot_ts` 較新時回傳 `seed_quote`；`update_futures_live_rows`、`update_futures_universe_live`、`background_intraday_rows`（期貨補快照）與 `_collect_futures_quote_map` 均改採 `snapshot_ts` 優先並套用新鮮度驗證。
- **3. 縮減期貨戰略室串流訂閱（`app.py`）**：
  - `update_futures_universe_live` 改為 `snapshot_fallback=True, subscribe=False`，禁止對全市場排行清單建立串流訂閱；`fetch_futures_contract_kbars` 亦改為 `subscribe=False`。
  - `update_futures_live_rows` 不論 `stream_only` 真偽皆透過 `sync_strategy_stream_scope` 同步並退訂移除之契約且呼叫 `get_stream_quotes(..., subscribe=False)`（保留 3 參數 `TypeError` 相容回退）；期貨獨立分析補傳 `stream_room='futures_independent'`。
  - 新增 `_prune_futures_scope_to_rows` 與 `_clear_strategy_room_stream_scopes`（安全清理直接、指定 `worker`、殘留 `<room>(?:_model)?_\d+` 與結算／連動 scope，不影響 `model_futures_held_*`／`index`／`options`），接線至 `render_intraday_auto_controls`、`render_stock_pool_futures_section`（空選股池／無對應契約）、`render_futures_main_table`、`render_futures_independent_table`、`_collect_futures_quote_map`（空集合清 scope、標的集合異動繞過節流立即退訂）與離開股票／期貨分頁清理。
- **4. 修復 `AttributeError: futures_strategy_editor_revision`（`app.py`）**：
  - 於啟動頂層補上 `if 'futures_strategy_editor_revision' not in st.session_state: st.session_state.futures_strategy_editor_revision = 0`；強化 `render_futures_quick_add` 與內部 `changed()` callback 的 `setdefault` 與安全讀寫（不依賴新增外部 helper，相容既有 AST 擷取測試）；並保護 `render_futures_strategy_room` 內所有讀寫與遞增。
- **測試與驗證**：
  - 新增 `tests/test_futures_table_price_stream_fixes.py`（涵蓋上述 4 項行為與接線測試；首輪 CI 因 fixture 缺 `當日高`／`當日低` 失敗，於 `6ae1b9e` 補齊），並將 `tests/test_core_calculations.py` 之 `test_futures_fragment_cached_decimal_and_settings_ui` 硬編 `2026/09/30` 改為動態前開市日與目前台北時間。
  - 本機驗證（無 `pandas`/`streamlit`）：`python3 -m py_compile app.py tests/test_futures_table_price_stream_fixes.py tests/test_core_calculations.py`、`ruff check *.py tests --select=E9,F63,F7,F82`（`All checks passed!`）、`PROTECTED CHANGED: []`、字串／AST 斷言檢查（`test_core_calculations.py:2121`、`2569-2573`）與純標準庫 `pytest -q tests/test_futures_table_price_stream_fixes.py tests/test_stock_futures_ui_sync.py tests/test_stock_indep_direction.py`（`13 passed, 6 skipped in 9.85s`）。
  - [PR #217](https://github.com/TsunaXX/Stock-app/pull/217) 已合併至 `main` `0f51ba6`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52752991044) Python 3.12（`1283 passed in 464.34s`，job `8m22s`）、Python 3.14（`1283 passed in 391.11s`，job `7m9s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/52752982812/job/163274324246)（`6s`）全數通過。
- **狀態**：已合併至 `main`；正式發布、執行／安裝版本：未知／未核對；正式環境部署與盤中／盤後實機驗收（精簡主表同步、小型南電期貨收盤價顯示、串流訂閱數收斂、`futures_quick_add` 操作）：待部署／待驗收。

## 2026-12-30 期貨與個股期貨模擬損益／損益%移入交易提醒、修復新增／查詢遺漏個股期貨（6245、2449）、更名「個股期貨(含小型)」

- 功能程式基準 `18ea2a1`，基準 `main` `a430e15`（PR #215 合併後狀態提交）；功能分支 `fix/futures-pnl-notice-full-universe`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`／`get_operation_model_version`）、`stock_day.py`、`model_tracking.py`、`index_policy.json` 或歷史交易資料（`PROTECTED CHANGED: []`）。
- **期貨戰略室與連動區塊之「模擬損益／損益%」移入「交易提醒」（`app.py`）**：
  - 新增 `_futures_notice_pnl_color` 與 `_futures_record_pnl_and_pct_html`（比照股票戰略室色碼 `#ff5252` 紅賺／`#00c853` 綠虧／`#90a4ae` 中性與格式 `模擬淨損益 <strong style="color:...">...</strong> 元（<strong style="color:...">...%</strong>）`）。
  - `apply_model_protection` 對期貨與連動個股期貨（`not stock`）的已進場／暫定收盤／已平倉／`模擬持倉` 紀錄，於單一 `交易提醒` 顯示 `模擬淨損益` 與 `損益%`（`模擬持倉` 依即時 `收盤價` 與 `futures_sync.evaluate_futures_trigger_and_pnl` 試算）；移除期貨戰略室（主表／獨立計算）、`render_stock_pool_futures_section` 與 `style_futures_row` 的 `模擬損益`／`損益%` 獨立欄位與樣式分支。
- **修復增減及快速查詢含期貨股票（如 `6245 立端`、`2449 京元電子`）未顯示個股期貨（`app.py`）**：
  - **根因**：`_load_stock_pool_futures_universe()` 原先讀取 `_cached_futures_strategy_state['universe']`（經 `compact_futures_strategy_state` 壓縮保留上限 32 筆契約），僅在為空時才呼叫 `fetch_futures_strategy_universe()`，導致未進入前 32 筆的個股期貨（實測 TAIFEX 完整清單含 `ROF:202701` 立端期貨、`GRF:202701` 京元電子期貨、`VOF:202701` 小型京元電子期貨）被靜默排除；另自動遞補股票未先補抓 `st.session_state.futures_list`。
  - **修正**：`_load_stock_pool_futures_universe()` 改為優先呼叫 `fetch_futures_strategy_universe(futures_rollover_cache_key())`（`@st.cache_data(ttl=300)` 完整期交所清單），僅在失敗或空白時回退本機／工作階段快取；自動遞補前補上 `if not st.session_state.futures_list: st.session_state.futures_list = fetch_futures_list()`。
- **區塊更名（`app.py`）**：「`🔗 股票選股池—對應個股期貨（含小型）`」更名為「`🔗 個股期貨(含小型)`」。
- **測試與驗證**：更新並擴充 `tests/test_stock_futures_ui_sync.py`（新增 `6245`/`2449` 完整清單優先於 32 筆壓縮快取測試、期貨與連動區塊 `交易提醒` 紅綠 `模擬淨損益`＋`損益%` 測試）；本機通過 `py_compile`、`ruff check --select=E9,F63,F7,F82`、`pytest -q tests/test_stock_futures_ui_sync.py tests/test_futures_sync_and_settlement.py tests/test_offline_highlight.py tests/test_trade_status.py tests/test_shioaji_limit_quotes.py`（`58 passed`）及 `tests/test_core_calculations.py tests/test_stock_sd9.py tests/test_stock_sd8_review.py tests/test_futures_ranking_identity.py`（`222 passed`）。
- [PR #216](https://github.com/TsunaXX/Stock-app/pull/216) 已合併至 `main` `577c480`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52735804267) Python 3.12（`8m36s`）、Python 3.14（`10m10s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/52735770094/job/163216407440)（`7s`）全數通過。
- **狀態**：已合併至 `main`；正式發布、執行／安裝版本：未知／未核對；正式部署與盤中實機驗收：待部署／待驗收。

## 2026-12-30 冷啟動漲跌停快照判定與手動更新、側邊欄名稱／代號修復、注意處置更新機制盤點、6416 候選誤標待進場修正

- 功能程式基準 `93cfa6e`，基準 `main` `f27b8a2`（PR #214 合併後狀態提交）；功能分支 `fix/limit-coldstart-sidebar-candidate`（已合併刪除）。未更動任何 `inspect.getsource` 策略指紋函式（`get_model_rules_version`／`get_operation_model_version`）、`stock_day.py`、`model_tracking.py`、`index_policy.json`、`render_postclose_maintenance`／`postclose_maintenance_window` 或歷史交易資料。
- **項目 1 — 冷啟動漲跌停判定與手動「即時更新最新成交價」（`stock_limit_view.py`、`app.py`）**：
  - **根因**：(a) 永豐 Shioaji Python SDK 的 `Snapshot.ts` 為台灣牆鐘時間 naive epoch ns，原 `pd.to_datetime(..., utc=True).tz_convert('Asia/Taipei')` 誤加 8 小時成未來時間，快照被 `source_time > now` 捨棄且 `strategy_row_limit_state` 判定失效；(b) `twstock.realtime.get` 漲跌停鎖死無新成交時回傳 `z='-'` 且不含 `y`/`u`/`w`；(c) `snapshot_limit_lock`／`limit_state` 尚未支援冷啟動 `snapshot_seed`／`stream_book`；(d) 手動按鈕 `btn_rt_update` 採 `price_only=True` 未更新 `_quote_time`、漲跌停價與 `狀態`。
  - **修正**：`stock_limit_view.py` 新增 `parse_shioaji_snapshot_ts`（區辨台灣牆鐘與 UTC epoch ns／ISO 字串，容許 `+2s` 時鐘偏移）、`snapshot_limit_lock` 並讓 `limit_state` 支援具成交量之 `stream_book`／`snapshot_seed`；`app.py` 強化 `_stream_store_snapshot`（`average_price`→`avg_price`、`change_type`、零價保護）、`_seed_missing_or_quiet_display_snapshots`（冷啟動補交易所備援）、`fetch_broker_stock_display_quotes`（每批 30 檔＋單檔重試與寫入顯示用 `snapshot_seed`）、`fetch_stock_display_fallback`（優先 `twstock.realtime.get_raw` 解析 `msgArray` 並於 `z='-'`、`v>0` 還原漲跌停鎖單價與 `change`/`change_rate`）、`strategy_row_limit_state` 與 `background_intraday_rows`（`漲跌幅` 缺值時以前一交易日 `_strategy_close` 推算，並限制 `_strategy_data_as_of < 當日`）、`render_stock_auction_prices`（以 `quiet_quotes` 優先供 `limit_frames` 判定 `漲停市價鎖單`／`跌停市價鎖單`，補 `avg_price` 回測參考與手動 `_quote_time` 末筆標示）、`render_stock_main_table` 冷啟動可見代號推導與主／獨立表獨立 `狀態` 重算迴圈（維持既有 `ma5_val` AST 形狀）；`btn_rt_update` 改為 `price_only=False` 並回寫 `limit_up`/`limit_down`、`狀態` 與 `exchange_fallback` 顯示快照快取（同步更新按鈕說明）。所有顯示用快照／備援均不進入 `model_tick_buffers` 或模型交易證據。
- **項目 2 — 側邊欄「6416（6416）」顯示異常修復（`app.py`）**：
  - **根因**：`ensure_market_stream_subscription` 原將 `_stream_contract_codes` 的第 2 欄（股票 `.symbol` 如 `TSE6416`）誤設為別名；精簡契約缺少 `Contract.name` 導致回退為代號；且側邊欄串流狀態寫在頂層靜態區塊而非 5 秒 `@st.fragment` 內，畫面停留在初期暫態標的。
  - **修正**：僅以 `contract.target_code` 建立期貨別名；新增 `_resolve_stream_contract_name` 於鎖外解析名稱（`contract.name` → 快取 → `load_local_stock_names` → `api.contracts.info` → `stock_data` → `twstock.codes`）；將串流狀態與 `⚠️ 暫無串流商品：` 移入 5 秒更新之 `render_shioaji_recovery()`，統一為半形 `名稱(代號)：狀態`（名稱等於代號時省略括號）並區分 `盤口報價備援`／`暖機報價備援`／`等待串流／報價`。
- **項目 3 — 上市／上櫃注意與處置名單更新機制盤點（唯讀未改邏輯）**：
  - 為「時段條件自動更新＋啟動還原快取＋手動按鈕」併行：`render_postclose_maintenance()`（`@st.fragment(run_every=60)`）僅在 `sources_open=True`（開盤前 `<08:30`、收盤後 `>14:30`／`21:00+` 與休市日）自動檢查更新（失敗／不完整每 15 分鐘重試）；盤中 `08:30–14:30` 凍結不自動抓取，僅還原本機／Google Sheet 快取（實測 `app_cache` `market_risk_data.updated = 2026/12/29 20:01:01`、`errors=[]`）。手動按鈕為「`🔄 更新上市／上櫃注意與處置名單`」與「`🔄 更新注意／處置名單`」。
- **項目 4 — `6416 瑞祺電通` 顯示「空·待進場」卻未模擬進場（`app.py`）**：
  - **根因**：實盤資料（`215.5` 相較 `MA5=184` 延伸 `+17.1%`）經策略正確阻擋（`觀察：逆日 5 日線延伸逾 5%，暫不逆勢進場`、`eligible=False`、`preview_only=True`、`tracking_only=True`）並產生 `候選｜...` 追蹤列，未建立模擬交易；但 `apply_model_protection` 的 `valid_candidate` 未排除 `_預判僅追蹤`／`reference`／`候選`／`待突破`／`待跌破`／`參考`，誤改寫為「`空·待進場`」。
  - **修正**：於 `apply_model_protection`、`has_trade_prediction_signal` 與 `record_model_table`（非自動更新情境）排除上述非可進場候選／參考列。
- **測試與驗證**：
  - 擴充 `tests/test_shioaji_limit_quotes.py`（`12 passed`）並更新 `tests/test_core_calculations.py` `test_stock_price_only_refresh_preserves_every_strategy_field`（同時驗證 `price_only=True` 與 `price_only=False` 及按鈕契約）。
  - `python3 -m py_compile app.py stock_limit_view.py tests/test_shioaji_limit_quotes.py tests/test_core_calculations.py` 與 `ruff check *.py tests --select=E9,F63,F7,F82` 通過；`PROTECTED CHANGED: []`。
  - 本機完整 `pytest -n auto -q`：**1269 passed**，另 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]` 2 項為本機磁碟 SQLite 寫入超過 `10s` 之既有時序測試不穩（未修改 `model_tracking.py`；循序重跑 `[True]` 通過、`[False]` 偶發逾時）。
  - [PR #215](https://github.com/TsunaXX/Stock-app/pull/215) 已合併至 `main` `7fb66fb`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52688706488) Python 3.12（`8m10s`）、Python 3.14（`7m5s`）與 [mirror](https://github.com/TsunaXX/Stock-app/actions/runs/52688673990/job/163059900334)（`5s`）全數通過。
- **狀態**：已合併至 `main`；正式發布、執行／安裝版本：未知／未核對；正式部署與盤中實機驗收（6865、6690、側邊欄名稱刷新、手動更新按鈕、6416 候選顯示）：待部署／待驗收。

## 2026-12-30 修復永豐 Shioaji 漲停鎖死個股（6865 抓不到、6690 遲緩）報價，並比對跌停與期貨

- 基準 `main` `13e6935`；分支 `fix/shioaji-limit-locked-quotes`（未合併前為本機／分支狀態，非 GitHub `main` 最新狀態）。
- **根因**：漲停鎖死個股的 `QuoteSTKv1` 多為僅五檔變動、`volume<=0` 或總量不變封包，原 `_stream_payload` 視為「非新成交」直接捨棄，冷啟動無報價（6865 顯示缺資料）、靜默個股快取過舊（6690 遲緩）；`stream-only` 自動更新亦不會補快照。
- **修正（`app.py`）**：`_stream_payload` 將僅五檔／零量封包存為僅供顯示的 `stream_book`（不進模型 tick 緩衝與成交證據），零／負收盤價不污染報價，五檔不因無檔位成交封包被覆蓋；新增 `_seed_missing_or_quiet_display_snapshots`（冷啟動 30 秒、靜默 45 秒節流，每批 30 檔，僅顯示用快照）；`render_stock_auction_prices`、`refresh_daytrade_metrics_for_codes`（標示「待新成交」仍阻擋進場）、`background_intraday_rows`、`_collect_futures_quote_map` 接入；`get_strategy_intraday_history` 排除顯示用報價。
- **跌停／期貨比對**：跌停買價為 0 時價差曾算出異常檔數，股票主表／獨立表／期貨策略列／模型取樣皆加入 `bid>0 and ask>0` 保護；期貨零價封包不覆蓋既有高低開均價並納入同一補快照機制。
- **測試**：新增 `tests/test_shioaji_limit_quotes.py`（7 項）；完整 `pytest -n auto` 1265 項通過，另 1 項 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False]` 為既有時序不穩（未修改 `model_tracking.py`；同程式單獨重跑一次失敗、一次通過，`main` 單獨跑通過）。`py_compile`、`ruff` 通過。
- [PR #214](https://github.com/TsunaXX/Stock-app/pull/214) 已合併至 `main`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52676857628) Python 3.12／3.14／`mirror` 全數通過。
- **狀態**：已合併；正式部署與盤中實機驗收（6865、6690、跌停股、期貨）：待部署／待驗收。

## 2026-12-30 股票當沖 SD9 升版、選股池連動個股期貨（含小型）、結算三日近遠月價差視窗與移除舊盤後排名 UI

- 功能程式基準 `b0795b8`，基準 `main` `1425e32`（PR #212 合併後狀態提交）；功能分支 `feat/sd9-stock-futures-settlement`。未更動 `index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs`、Google Sheet 結構或歷史交易資料，既有 `SD2`–`SD8` 與 `FD2` 行為完整保留。
- **股票當沖 SD8 → SD9 升級（`stock_day.py`、`model_tracking.py`、`app.py`）**：
  - **版本與鏈結**：新增 `sd9()`（`-sd9-rr12`），沿用 `sd9 → sd8 → sd7 → sd6 → sd5 → sd4 → adaptive_exit → enabled` 繼承既有保利（含 `0.70R → +0.20R`）與缺口恢復保護；`get_model_rules_version(True)` 納入 `limit_chase_blocked`／`retry_reason` 並升為 `-sd9-rr12`，`model_version_display_labels` 新增 `-SD9`；保留指紋函式 docstring 不動。
  - **開盤強勢預篩（`09:05–09:09`）**：SD9 `pullback_setup(..., sd9=True)` 開放 `09:05–09:09`（`09:04` 仍阻擋；SD8 維持 `< 09:10` 阻擋），須同時通過累積量比 `≥ 0.85`、近 5 分量比 `≥ 1.20`、盤中延伸 `≥ max(3*tick, 0.20*ATR)`、嚴格收盤站上／跌破 VWAP 與前根收盤、`guard_crosses ≤ 1`。
  - **漲跌停防追（`limit_chase_blocked`）**：距漲／跌停剩餘空間須同時滿足 `≥ 1.5%`、`≥ 3 跳`、`≥ 1.25R`（取進場價與即時收盤較不利者），統一套用於 `pullback_setup`、`orb_failure_setup` 與 `calculate_daytrade_filter_result` 突破型。
  - **回測抗洗盤緩衝與硬風險上限（`weakness()`）**：回測／反轉型於進場 `≥ 300s` 且 `MFE < 0.25R` 時，VWAP 緩衝為 `min(max(2*tick, 0.20%*VWAP), 0.20*risk)`、軟門檻 `0.40R` 並須連續 2 筆確認（`未守穩序號`，收復即清除）；另設 `≥ 120s` 且 `MFE < 0.25R` 之 `0.65R` 硬風險上限，單筆立即出場（`< 300s` 或 `MFE < 0.15R` 記 `假突破快砍`，否則 `突破未守穩`），不吃滿 `1.0R` 停損。
  - **二次重入規則與單日上限（`retry_reason()`、`model_tracking.py`）**：首次洗盤出場（`突破未守穩`／`假突破快砍`）於近 5 分量比 `≥ 1.15`、收復 VWAP＋兩分突破且收復前錨價（或具 `回測守穩`／`急勢`）時縮短冷卻至 `90s`；一般 `停損`／`動能反轉` 維持 `180s`、連敗（`連續停損 ≥ 1`）維持 `300s`＋結構收復；`ModelTracker.reenter()` 跨鏈彙算同商品當日成交次數並傳入 `daily_reentries`，上限單檔當日最多重入 `2` 次（最多 3 筆成交）。
- **選股池連動個股期貨與跨室去重（`futures_sync.py`、`model_tracking.py`、`app.py`）**：
  - 於「股票戰略室」主表 `@st.fragment` 刷新週期內新增「🔗 股票選股池—對應個股期貨（含小型）」區塊（與選股池共享排序、增刪連動與 `configure_intraday_auto_timer('stock')` 自動更新間隔，非阻塞快取＋節流串流報價 `snapshot_fallback=False`；無對應契約時顯示提示）。
  - `filter_stock_pool_futures` 嚴格篩選個股期貨（排除指數／ETF），緊鄰並排 `標準型 (2000股)` 與 `小型 (100股)`；`resolve_futures_contract_spec` 與 `evaluate_futures_trigger_and_pnl` 依期貨自身即時價判定觸價並重用 `model_tracking.entry_economics()`／`trade_pnl()`（含個股期 `2000`／`100` 股、指數期點值 `TX:200/MTX:50/TMF:10/TE:4000/TF:1000`、ETF 期乘數、雙邊手續費、滑價與 `0.00002` 期交稅）。
  - `deduplicate_futures_tracking_signals`（`futures_sync.py`）與 `ModelTracker`（`model_tracking.py`）依 `契約鍵` 跨室去重：同標的標準型與小型各自獨立追蹤，同一契約鍵在期貨戰略室與股票連動期貨僅保留單一追蹤紀錄（期貨戰略室優先、不重複建倉與重複計損益）；`record_model_table(..., sync_room='stock')` 接線完成。
- **結算三日視窗與近遠月價差建議（`futures_settlement.py`、`app.py`）**：
  - 重用既有 `get_near_month_futures_settlement()` 與 `fetch_official_market_holidays()`（無寫死假日表），自動判定 `T-2`／`T-1`／`T 日 13:30 前` 結算三交易日視窗（遇假日順延、過 `13:30` 自動切換次近月）。
  - 期貨戰略室（主表＋獨立計算）與股票戰略室連動期貨表於結算三日視窗內皆緊鄰並列近月／遠月（以整數 `_pair_order`＋`_pair_leg_order` 維持排序不拆組），顯示 `近遠月價差`（遠月無成交價時安全退回買賣中價或 `—`＋流動性不足警示），並於表下渲染量化轉倉與價差鎖定套利建議；全線嚴守台股紅漲綠跌慣例（`#ff7373` 紅漲／獲利／有利、`#55d6a8` 綠跌／虧損／不利、`#94a3b8` 中性）與 `<700px` 行動版樣式。
- **移除舊盤後排名 UI（`app.py`）**：移除期貨／股票主表與獨立計算 4 處 `render_strategy_ranking(...)` UI 呼叫與期貨戰略室 3 處多餘 `refresh_strategy_ranking_snapshots(...)` 呼叫（保留既有函式定義以維持既有 AST 單元測試相容），並將共用 `style_futures_row` 維持為頂層具名函式以相容既有樣式測試。
- **測試與驗證（本機重跑）**：
  - 新增 `tests/test_stock_sd9.py`、`tests/test_futures_sync_and_settlement.py`、`tests/test_stock_futures_ui_sync.py`，更新 `tests/test_core_calculations.py`、`tests/test_stock_sd7_and_recovery.py`、`tests/test_stock_sd8_review.py`。
  - `python3 -m py_compile *.py` → 通過；`ruff check *.py tests --select=E9,F63,F7,F82` → `All checks passed!`。
  - 全套 `pytest`（本機對齊 `requirements.txt` 之 `streamlit==1.61.1`、`pandas==3.0.5`）：`PYTHONPATH=. /tmp/test_venv_stock/bin/pytest -n auto -q` 通過 `1258` 項（僅 1 項已知平行時序測試 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False]` 受高負載超時影響），接續單獨循序重跑 `pytest -q tests/test_model_tracking.py -k test_slow_cloud_does_not_block_ordered_local_evidence_or_retry` → `2 passed`，合計 **1259/1259 通過、0 實質失敗**。
  - [PR #213](https://github.com/TsunaXX/Stock-app/pull/213) 於 2026-12-30 11:24:47（Asia/Taipei）合併至 `main` `bc3d436`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52669513766) Python 3.12（`1259 passed in 443.67s`，job `7m58s`）、3.14（`1259 passed in 378.64s`，job `6m47s`）與 `mirror`（`5s`）全數通過。
- **狀態**：已合併至 `main`；正式發布、執行／安裝版本：未知／未核對；正式環境部署與盤中／結算視窗／`<700px` 手機版實機驗收：待部署／待驗收。

## 2026-12-30 修復股票獨立計算表 `indep_direction` `NameError`

- 功能程式基準 `d797f55`，基準 `main` `8816fc3`（PR #211 合併後狀態提交）；功能分支 `fix/stock-indep-direction-nameerror`。未更動策略邏輯、`index_policy.json`、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料。
- **根因（`app.py:30425-30448`、`30745`、`30773`）**：`indep_direction` 原本僅於 `if risk_preview_enabled:` 內由 `st.radio` 賦值，當關閉「啟用附加分析層」時，`render_stock_independent_table` 呼叫 `record_model_table('stock_independent', df_indep, True, indep_strategy_mode, indep_direction)` 與 `render_stock_auction_prices(..., indep_direction)` 會拋出 `NameError`。
- **變更內容**：於 `if risk_preview_enabled:` 之前比照 `indep_strategy_mode`／`indep_compact_table` 初始化 `indep_direction = st.session_state.get('indep_risk_direction', '系統自動')`，並新增純標準庫回歸測試 `tests/test_stock_indep_direction.py`。
- **驗證**：本機通過 `python3 -m py_compile app.py tests/test_stock_indep_direction.py`、`ruff check app.py tests/test_stock_indep_direction.py --select=E9,F63,F7,F82` 與純標準庫 `pytest -q tests/test_stock_indep_direction.py tests/test_stock_sd8_review.py tests/test_stock_signal_help.py tests/test_alert_sound_and_recent_format.py`（`12 passed in 9.80s`）。[PR #212](https://github.com/TsunaXX/Stock-app/pull/212) 於 2026-12-30 09:10:07（Asia/Taipei）合併至 `main` `66d1ca6`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52650881436) Python 3.12（`1240 passed in 387.15s`，job `6m55s`）、3.14（`1240 passed in 455.28s`，job `8m13s`）與 `mirror`（`7s`）全數通過。正式環境部署與關閉附加分析層實機操作待部署／待驗收。

## 2026-12-29 股票戰略室盤中操作檢討與 SD8 修正（含重入／重擬補強）

- 功能程式基準 `ad14cdc`，基準 `main` `2605a0f`（PR #210 合併後狀態提交）；功能分支 `fix/stock-sd8-intraday-review`。未更動 `google_apps_script.gs`、Google Sheet 結構／歷史交易資料、`index_policy.json`（維持 `IG7-bb7c16f9`）或期貨 `FD2`，既有 `SD2`–`SD7` 行為以 `-sd8-rr12` 隔離保留。
- **唯讀稽核摘要（Google Sheet `台股全盤戰略室` `model_day:20261229`／`model_patch:20261229`）**：2026-12-29 09:00–13:30 股票戰略室共建立 6 筆計畫（1 筆失效、5 筆完整驗證結案、0 缺口），**1 勝 4 敗、淨損 -7,654 元**：
  - `4540` 多頭 `VWAP回測轉折` 保利 `+329`（09:05 過早、進 74.6 距 VWAP +1.52%）、`2464` 多頭 `VWAP回測轉折` 假突破快砍 `-4,442`（09:09 過早、進 196 距 VWAP +1.53%、近 5 分量比 0.87）、`4540` 空頭 `回測|74.9` 假突破快砍 `-1,770`（逆大盤偏多且高於 MA5 +9.7%）、`6588` 多頭 `開盤假突破反轉` 失效（量比 0.22）、`6588` 多頭 `VWAP回測轉折` 假突破快砍 `-1,202`（量比 0.23、`MFE=0`）、`4540` 空頭 `回測|74.9`（2 次）突破未守穩 `-569`（逆大盤偏多且高於 MA5 +9.9%）。
  - 跨日唯讀核對 12/22–12/29 共 20 筆無缺口平倉淨損 `-22,201` 元（SD7 12/24–12/29 共 11 筆淨損 `-8,989` 元）；反事實套用下列規則後 SD7 翻正至 `+15,414` 元（整體翻正至 `+13,103` 元），完整保留兩筆 12/28 `6690` 獲利單。
- **變更內容（`stock_day.py`、`app.py`、`model_tracking.py`、`docs/MAINTENANCE_REFERENCE.md`）**：
  - `stock_day.py`：新增 `sd8()`（`-sd8-`），`sd7()` 涵蓋 `sd8()` 以繼承 `0.70R → 0.20R`、失敗冷卻與缺口恢復保護；`weakness()` 對 `SD8` 的 `回測支撐／壓力型` 套用回測雜訊保護；`pullback_setup` 改 `09:10` 起、嚴格轉向 `>`、累積量底線 `vol >= 0.45`、進場價距 `VWAP <= max(4*tick, min(0.30*atr, 0.015*vwap))`、進場價逆日 `MA5 >= 5%` 阻擋及預先接近 `recent >= 0.90`（若缺 `recent` 則須 `vol >= 1.0`）；`orb_failure_setup` 補 `vol >= 0.45` 與進場價逆日 `MA5 >= 5%` 阻擋。
  - `app.py`：`stock_pattern_plan` 將 `stretched` 改為方向一致判斷；`calculate_daytrade_filter_result` 對 `local_breakout` 補 `0.45 <= volume_ratio < 1` 並新增全當沖統一逆日 `MA5 >= 5%` 阻擋；`get_model_rules_version` 升為 `-sd8-rr12`、`model_version_display_labels` 新增 `-SD8`；`model_tracking_samples` 優先輸出 `plan['blocking_reason']`；同步更新說明（保留既有指紋函式 docstring 與測試必要關鍵字）。
  - `model_tracking.py`：`entry_permissions` 與 `reenter()` `permit_bridge` 補橋接 `條件快照` 與 `觸發條件`；`replan()` 補齊 `新計畫前次累計成交量` 與 `quiet_stock` 零缺量連續性檢查（含 `merge_trades` 合併欄位）。
- **測試與驗證**：新增純標準庫 `tests/test_stock_sd8_review.py`，更新 `tests/test_stock_sd7_and_recovery.py`、`tests/test_fresh_reentry.py` 與 `tests/test_core_calculations.py`。本機完成 `python3 -m py_compile *.py`、`ruff check *.py tests --select=E9,F63,F7,F82` 與純標準庫 `pytest -q tests/test_stock_sd8_review.py tests/test_stock_signal_help.py tests/test_alert_sound_and_recent_format.py`（`11 passed in 8.88s`）。[PR #211](https://github.com/TsunaXX/Stock-app/pull/211) 於 2026-12-30 08:38:20（Asia/Taipei）合併至 `main` `5de1fcd`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52646227467) Python 3.12（`1239 passed in 428.86s`，job `7m39s`）、3.14（`1239 passed in 329.24s`，job `6m4s`）與 `mirror`（`6s`）全數通過。
- **狀態**：正式環境部署與下一交易日 09:00–13:30 實盤待部署／待驗收。

## 2026-12-29 全局提醒音效與各計畫進場提示音強化

- 功能程式基準 `ca9c5a4`，基準 `main` `fc40d3c`（PR #209 合併後狀態提交）；功能分支 `feat/global-alert-sound-entry-chimes`。未更動策略邏輯、`index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料，亦未變動任何 `inspect.getsource` 策略指紋函式。
- **全局開關（`app.py`）**：將 `🔔 提醒音效`（`alert_sound_enabled`，預設開啟，同步寫入本機 `CONFIG_FILE` 與共用 `display_settings['alert_settings']`）由 `if active_plan:` 移至 `with st.sidebar:` 之「🔔 全局提醒」區塊，全分頁共用單一開關並於各 `@st.fragment` 之前完成初始化。
- **明確進場提示音與優先序（`app.py`）**：
  - `_alert_sound_data_uri` 新增 `fill` 專屬三音上升提示音（`C6→E6→G6`，合成振幅 `0.50`、播放音量 `0.85`），與 `entry`（可進場／條件觸發）、`exit`（出場／取消／失效）、`warning`（接近／動能偏弱，音量皆為 `0.6`）明確區分。
  - `queue_alert_sound` 加入優先序（`fill: 3 > entry/exit: 2 > warning: 1`），避免同輪先入列的實際進場音效被後續較低優先序提示覆蓋。
- **三區全覆蓋**：
  - **股期戰略室**：`apply_model_protection` 區分新進場（`進場提醒：`／`🚨`／`fill`）與出場／取消（`exit`），`notify_signal_state_changes` 區分 `條件觸發`（`entry`）與 `接近進場`（`warning`）；補齊期貨獨立與股票獨立表呼叫 `flush_alert_sound()`。
  - **指數操作計畫**：`render_short_wave_status`（`進場`）與 `render_index_entry_alert`（`已進場 ...（模擬）`）改播 `fill` 並標示 `進場提醒｜`／`🚨`。
  - **選擇權操作計畫**：`render_operation_protection` 新增 `session_state` 狀態變化追蹤（首次載入不洗版，保留原 `st.caption`），新進 `模擬持倉` 播 `fill`、轉為 `已平倉`／`訊號失效` 播 `exit`；於 `render_active_operation_plan` 結尾統一呼叫 `flush_alert_sound()`。
- **測試與文件**：擴充純標準庫 `tests/test_alert_sound_and_recent_format.py`（涵蓋 `fill` WAV、優先序、音量區分、選擇權進出提醒與側邊欄全局接線），同步更新 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile`、`ruff check --select=E9,F63,F7,F82` 與 `pytest -q tests/test_alert_sound_and_recent_format.py tests/test_stock_signal_help.py`（`7 passed in 7.35s`）通過。[PR #210](https://github.com/TsunaXX/Stock-app/pull/210) 於 2026-12-29 19:38:41（Asia/Taipei）合併至 `main` `2eefe78`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52511168813) Python 3.12（`1232 passed in 446.73s`，job `7m52s`）、3.14（`1232 passed in 431.36s`，job `7m52s`）與 `mirror`（`7s`）全數通過。正式站重新部署後側邊欄開關操作、三區進場提示音與 `<700px` 手機版實機瀏覽器播放待驗收。

## 2026-12-29 指數操作計畫最近五筆格式／點數差距與提醒音效

- 功能程式基準 `97e844b`，基準 `main` `bedd73a`（PR #208 合併 commit）；功能分支 `feat/index-recent-points-and-alert-sound`。未更動策略邏輯、`index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料。
- **最近五筆模型交易（`app.py:style_index_recent_trades`）**：
  - `模擬進場`、`模擬出場` 改以 `_format_compact_number(value, 2)` 顯示，移除小數點及多餘尾端 0（如 `38000.0` → `38,000`，未出場顯示 `—`）。
  - 於 `模擬出場` 後新增 `點數差距` 欄，依方向計算 `dir_sign * (exit - entry)`（獲利紅字 `+50`、虧損綠字 `-50`、平盤 `0`、未出場 `—`）。
- **提醒音效（`app.py`）**：
  - 新增 `🔔 提醒音效` 開關（`alert_sound_enabled`，預設開啟），與 `記錄新交易` 並排置於操作計畫上方；異動時同步寫入本機 `CONFIG_FILE` 與共用 `display_settings['alert_settings']['values']['sound_enabled']`（支援跨裝置 Google Sheet 同步）。
  - 新增 `_alert_sound_data_uri`（純標準庫 WAV 快取：`entry`／`exit`／`warning`）、`queue_alert_sound`（同輪僅播最後一筆）與 `flush_alert_sound`（零高度 `<audio autoplay playsinline>`，不推擠卡片），安全接線至 `render_short_wave_status`、`render_index_entry_alert`、`notify_signal_state_changes` 與 `apply_model_protection`。
- **測試與文件**：擴充 `tests/test_index_ig7.py`（`test_style_index_recent_trades_colors`），新增純標準庫 `tests/test_alert_sound_and_recent_format.py`，同步更新 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile`、`ruff check --select=E9,F63,F7,F82` 與 `pytest -q tests/test_alert_sound_and_recent_format.py tests/test_stock_signal_help.py`（`6 passed`）通過。[PR #209](https://github.com/TsunaXX/Stock-app/pull/209) 於 2026-12-29 19:02:25（Asia/Taipei）合併至 `main` `5a824da`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52505082162) Python 3.12（`1231 passed in 488.93s`，job `8m42s`）、3.14（`1231 passed in 307.95s`，job `5m52s`）與 `mirror`（`5s`）全數通過。正式站重新部署後畫面與實機瀏覽器音效播放待驗收。

## 2026-12-29 股票平倉後重入進場異常修復（批次橋接與靜盤量連續性）

- 基準 `main` `59ad4c9`；功能分支 `fix/stock-reentry-bridge-and-quiet-gap`。未更動 `google_apps_script.gs`、Google Sheet 結構或歷史交易資料，亦未放寬既有 SD7（`stock_day.retry_reason` 失敗後等量價重啟）或資料缺口防護。
- **盤中根因（`6588` 東典光電 2026-12-29 實盤 `model_patch:20261229`）**：當日 09:52 已模擬進場 89.1 並於 09:54 `假突破快砍` 平倉，後續同日新計畫（進 90.6）須經 `ModelTracker.reenter()` 放行，但該筆持續卡在 `重入等待原因: 等待平倉後原策略與即時盤面重新驗證`。
- **變更內容（`model_tracking.py`、`tests/test_fresh_reentry.py`）**：
  - `ModelTracker.reenter()`：`permit_bridge` 補齊橋接 `候選已重估`、`候選計畫`、`市場環境`，且 `fresh` 判斷、SD7／FD2 重試檢查與 `seed` 快照複製改讀 `sample`（並避免 `None` 覆寫候選快照），使 5 秒批次內先於最後一筆 `ticks[-1]` 觸價的成交也能依當時已生效的候選計畫觸發模擬進場。
  - `ModelTracker.reenter()` 與 `merge_trades()`：股票重入補齊 `重入前次累計成交量` 與 `volume_delta == 0` 靜盤連續性判斷（比照 `advance()`），序號連續且零缺量時不再因間隔超過 30 秒誤判斷線；若有缺量（`volume_delta > 0`）仍嚴格阻擋。
- 驗證（定向，未跑全套 pytest）：`py_compile`、`ruff check --select=E9,F63,F7,F82`、`tests/test_fresh_reentry.py`（`39 passed`，含批次橋接與靜盤量連續性回歸測試及 Apps Script 執行鏈驗證）與 `tests/test_stock_sd7_and_recovery.py` 全數通過。

## 2026-12-28 Google OIDC 登入牆（`st.login()` 白名單）

- 功能程式基準 `f3363f2`，基準 `main` `f8988a5`（含 PR #206）；功能分支 `feat/google-oidc-login-gate`。未更動策略邏輯、`index_policy.json`、`google_apps_script.gs`、Google Sheet 結構或任何歷史交易資料；不包含任何金鑰或個人 Email。
- **變更內容（`app.py`、`requirements.txt`、`tests/test_google_oidc_login.py`）**：
  - `requirements.txt` 將 `streamlit==1.61.1` 改為 `streamlit[auth]==1.61.1`（安裝 `Authlib` 與 `httpx` 以支援 `st.login()`）。
  - `get_app_secret` 新增 `allowed_user_emails`／`ALLOWED_USER_EMAILS` 別名。
  - 新增 `_parse_allowed_user_emails`、`_has_oidc_auth_config`、`_read_oidc_claim` 與 `enforce_google_login()`，並於 `st.title` 之後、所有快取載入／Google Sheet 還原／`restore_shioaji_login()`／側邊欄之前執行：未設定 `[auth]` 與 `allowed_user_emails` 時維持相容（不擋本機開發／CI）；若僅設定其一則 fail-closed 阻擋；兩者皆設定後，僅放行已登入、`email_verified` 不為 `False` 且位於白名單內的 Google 帳號。側邊欄於啟用 OIDC 時顯示登入帳號與「登出系統」按鈕（`st.logout`）。
  - 維持 Streamlit Sharing 殼層可由排程載入登入頁而不進入休眠，且未登入前不會觸發永豐 API 自動登入或載入任何資料。
- 驗證：`python3 -m py_compile app.py tests/test_google_oidc_login.py` 與 `ruff check app.py tests/test_google_oidc_login.py --select=E9,F63,F7,F82` 通過。[PR #207](https://github.com/TsunaXX/Stock-app/pull/207) 於 2026-12-28 21:44:19（Asia/Taipei）合併至 `main` `65323be`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/52305988825) Python 3.12（`1224 passed in 493.77s`，job `8m49s`）、3.14（`1224 passed in 494.80s`，job `8m55s`）與 `mirror`（`6s`）全數通過。正式環境部署、Google Cloud OAuth Client 建立與 Streamlit Secrets（`[auth]` + `allowed_user_emails`）設定待使用者完成後驗收。

## 2026-12-28 最近五筆模型交易上色與 60 分 K 盤中先行判讀

- 基準 `main` `78436ee`（含 PR #205）；功能分支 `feat/index-recent-colors-and-forming-60m`。未更動 `index_policy.json`（維持 `IG7-bb7c16f9`）、`completed_index_hour_bars`、`google_apps_script.gs`、Google Sheet 結構／歷史交易資料，亦不變動既有的模擬進出場與共振規則。
- **「最近五筆模型交易」文字上色（`app.py:style_index_recent_trades`）**：
  - 保留既有 9 欄與順序，依台股慣例上色：偏多／盈利為紅（`#ff7373`）、偏空／虧損為綠（`#55d6a8`）、缺口／異常為黃（`#fbbf24`）、持倉／等待為青（`#67e8f9`）。
- **「日線費波撐壓 × 60 分 K 趨勢」免等收滿 60 分 K 先行判讀（`app.py`、`short_wave_v4.py`、`index_policy.py`）**：
  - 新增 `build_index_hour_bars` 與 `calculate_forming_hourly_index_plan`：將盤中進行中 60 分 K（含剛開盤只有即時價的 1 分鐘形成棒）納入即時趨勢與進場空間／點位試算，並放寬安靜時段已結束小時的補棒容忍（`>= 30` 分鐘）；`calculate_hourly_index_plan(..., forming=True)` 以完成棒 ATR 計算風險避免開盤窄幅縮水。
  - `calculate_operation_snapshot` 依序取用：新鮮完成棒 → 寬容完成棒 → 進行中棒；有新鮮完成棒時亦附加 `forming_preview` 供盤中參考（若完成棒盤整／風報比不足則顯示進行中先行卡片）。
  - 嚴格隔離：進行中 60 分 K 不會發布 `日線／60分K` 模型單（`index_timeframe_specs` 排除 `forming`），`short_wave_v4.context` 與 `index_policy.attach` 亦視為未確認。
- 驗證（定向，未跑全套 pytest）：`py_compile`、`ruff check --select=E9,F63,F7,F82` 通過；`tests/test_index_ig7.py`（`21 passed`，含新增上色與進行中 60 分 K 測試）、`tests/test_index_ig6.py`／`tests/test_index_policy.py`／`tests/test_index_background.py`／`tests/test_operation_model_tracking.py`（`101 passed`）及 `tests/test_market_automation.py` 定向測試（含 `test_full_index_option_pages_update_analysis_with_opt_in_model_recording`，`3 passed`）全數通過。全套測試交由 PR GitHub Actions CI；正式環境部署與盤中實測待驗收。

## 2026-12-26 股票訊號提醒提示精簡與過時說明清理

- 功能程式基準 `6a5add2`，基準 `main` `976de0c`（PR #203 合併 commit）；功能分支 `docs/signal-help-and-outdated-notes`。未更動策略邏輯、`index_policy.json`（維持 `IG7-bb7c16f9`）、`stock_history.py`、`stock_intraday_reference.py`、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料。
- **介面與註解調整（`app.py`、`add_simulation.py`、`docs/MAINTENANCE_REFERENCE.md`）**：
  - 新增 `format_stock_signal_help` 並改寫 `stock_signal_help`：將「上市／上櫃注意與處置名單更新」置頂於第一行，首次部分失敗改顯示 `last_attempt`，精簡為四段並保留 `補齊中`、`待新成交`、`缺資料`、`量弱`、`低分`、`待價` 六個關鍵字；不動獨立分析 `進出場預判` 問號、期貨提示與既有抓取失敗警示。
  - 依 `stock_app.md` 清理過時說明與註解：`indep_strategy_mode` help、`_is_opening_micro_window` docstring、`calculate_daytrade_metrics` 預設 `interval_label` 統一改為 `1 分 K` 口徑，釐清累積量比較為含當日共三日（對比前兩日）；更新 `Goodinfo` 說明、`process_stock_task` 間隔註解、TPEx 解析／日 K 指標／選擇權保證金註解，並更新 `add_simulation.py` 之 `IG6+ (IG6/IG7)` 註解。
  - 額外更新過時 UI 說明：`🎯 日線費波撐壓 × 15 分 K 確認` 說明、`_model_column_config`（`保利價`、`保利狀態`、`保利規則`、`可執行進場區間`）與 `📘 模型勝率追蹤使用說明`（補齊 IG7 規則、60 日極值突破由 20 日／盤中結構接手、`反向收緊保利`），以及費波圖表字體設定提示；同步更新 `docs/MAINTENANCE_REFERENCE.md`。
  - **刻意保留**：`calculate_risk_filter_result` 與 `calculate_daytrade_filter_result` 原 docstring（避免變動 `get_strategy_model_version` 的 `inspect.getsource` 策略指紋）及 `disposition_tomorrow_codes` 舊鍵名註解。
- 驗證：`python3 -m py_compile app.py add_simulation.py tests/test_stock_signal_help.py`、`ruff check app.py add_simulation.py tests/test_stock_signal_help.py --select=E9,F63,F7,F82` 與 `pytest -q tests/test_stock_signal_help.py`（`2 passed`）通過。[PR #204](https://github.com/TsunaXX/Stock-app/pull/204) 於 2026-12-26 11:01:40（Asia/Taipei）合併至 `main` `43eecb4`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51886445544) Python 3.12（`1211 passed in 547.03s`，job `9m41s`）、3.14（`1211 passed in 416.30s`，job `7m35s`）與 `mirror`（`7s`）全數通過。正式環境部署後桌面版與 `<700px` 手機版懸停／點擊問號實測待驗收。

## 2026-12-25 補齊 IG7 15 分 K 虧損側「縮減風險」跨裝置事件還原

- 功能程式基準 `217a891`，基準 `main` `66baf9e`（PR #202 合併 commit）；功能分支 `fix/ig7-15m-loss-floor-restore`。未更動 `index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs`、Google Sheet 結構或任何策略進出場條件。
- **修復（`model_tracking.py`、`tests/test_index_ig7.py`）**：
  - `event`（L422）與 `restore_profit_protection`（L622）補上 IG7 15 分 K 判斷（`計畫類型 == '日線／15分K'` 且 `revision >= 7`），確保 15 分 K 反向收緊寫入 `縮減風險` 事件時同步保存 `保利價` 等保護欄位，且跨裝置重載後還原為 `保利狀態 = '縮減風險'` 而非誤顯為 `保利中`。
  - 於 `test_15m_reversal_tightens_profit_and_loss_side_without_widening_stop` 補上事件快照與 `restore_profit_protection` 回歸斷言。
- 驗證：`python3 -m py_compile model_tracking.py tests/test_index_ig7.py` 與 `ruff check model_tracking.py tests/test_index_ig7.py --select=E9,F63,F7,F82` 通過（本機環境未安裝 `pandas`／`pytest`，定向及完整 `pytest` 交由 PR GitHub Actions CI）；正式環境部署與實測待驗收。

## 2026-12-25 短波 5 分 K 移動保利隨卡片一併隱藏與精簡模型勝率追蹤選單

- 功能程式基準 `7158426`，基準 `main` `f719f16`（PR #201 合併 commit）；功能分支 `fix/wave-card-and-model-menu`。未更動策略邏輯、`index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料。
- **介面調整（`app.py`）**：
  - 「短波當沖（5 分 K）」恢復 `short_protection = index_plan_protection_card(short_model)`，並移除 `if not short_wave:` 單獨繪製 `移動保利` 卡片的區塊，使 `移動保利` 在未出 5 分 K 計畫時隨其他 5 分 K 卡片一併隱藏，不再單獨隱藏或單獨顯示。
  - 精簡「模型勝率追蹤」選單：移除已由 `A2` 取代的舊版 `股票當沖｜攤平與加碼模擬 A1` 摺疊選單（`render_model_tracking_room` 僅保留 `A2`；底層 `stock_add_comparison` 函式維持相容）。
- **測試補強（`tests/test_index_ig7.py`、`tests/test_model_tracking.py`、`tests/test_market_automation.py`）**：
  - 更新 UI 結構斷言與 `test_model_tracking.py` 之 `A1`／`A2` expander 檢查。
  - 補齊 `tests/test_market_automation.py` mock tracker 缺少的 `index_recent_trades` 並對齊 IG7 新增 `類型` 欄位後的索引（修正 PR #200／#201 CI `StopIteration`）。
- 驗證：`python -m py_compile`、`ruff check --select=E9,F63,F7,F82` 與 UI 結構斷言通過（本機未安裝 `pandas`／`streamlit`，完整 `pytest` 交由 PR GitHub Actions CI）；正式環境重新部署與畫面實測待驗收。

## 2026-12-25 指數操作計畫即時更新鈕位置調整與未出 5 分 K 隱藏移動保利

- 功能程式基準 `f5183c9`，基準 `main` `c3e5508`；功能分支 `fix/index-ui-refresh-and-trailing-card`。未更動策略邏輯、`index_policy.json`（維持 `IG7-bb7c16f9`）、`google_apps_script.gs` 或 Google Sheet 結構／歷史交易資料。
- **介面調整（`app.py`、`tests/test_index_ig7.py`）**：
  - 將「指數操作計畫」的 `↻ 即時更新` 按鈕（`refresh_trade_plan_live`）從 `render_operation_plan` 移至 `自動更新間隔（秒）`（`index_scenario_seconds`）選擇秒數 `-`／`+` 右方（採 `st.columns([3, 2, 5], vertical_alignment='bottom', gap='small')` 對齊）。
  - 「短波當沖（5 分 K）」在未出 5 分 K 計畫（`recorded_short` 為否或無有效 5 分 K 計畫）時，`short_protection` 設為 `None`，隱藏 `移動保利` 卡片。
- 驗證：`python -m py_compile app.py tests/test_index_ig7.py` 與 `ruff check app.py tests/test_index_ig7.py --select=E9,F63,F7,F82` 通過，並通過新增 UI 結構斷言 `test_ui_refresh_button_next_to_interval_and_hides_unissued_short_protection`（本機未安裝 `pandas`／`streamlit`，完整 `pytest` 交由 PR GitHub Actions CI）；正式環境重新部署與畫面實測待驗收。

## 2026-12-25 指數操作計畫升版 IG7 與操作介面精簡

- 基準 `main` `b8ac9b9`；功能分支 `feat/ig7-index-policy`，策略標籤 `IG7-bb7c16f9`。未更動 `google_apps_script.gs`、Google Sheet 結構／歷史交易資料，既有 `IG1`–`IG6`／`SD2`–`SD7`／`FD2` 行為以 `revision >= 7` 隔離。
- **策略升版（`index_policy.json`、`index_policy.py`、`short_wave_v4.py`、`app.py`、`model_tracking.py`）**：
  - 動態短波停損上限（日 ATR × `0.12`，夾於 `45`–`90` 點）與三週期共振放量動能通道（量比 ≥ `1.3` 且 15 分同向突破時：延伸 `1.6 ATR`、追價 `0.25R`、發布偏離 `0.75R`）。
  - 60 日費波極值突破或原點不可達時，由 20 日費波／盤中結構（`vwap`、`opening_high`、`opening_low`）接手（保留 `1.5 ATR` 禁追與反向急變暫停）。
  - 快砍秒數放寬為 `[90, 180, 360]`、短波突破失敗 `120s`／EMA5 失守 `180s`；共振短波目標上限放寬至 `2.4R`（同步更新 `snapshot['short_wave']` 顯示副本）與移動保利新階梯（`0.5R` 減風險、`0.7R` 保本、`1R→0.4R`、`1.4R→0.8R`、`1.75R+` 留 `0.6R`）。
  - 15 分 K 持倉遇盤中反向突破主動收緊保護（浮盈收緊至保本價與前 15 分樞紐較嚴格者並標記 `反向收緊保利`；未浮盈於不擴大原停損前提下縮減風險並維持停損計列）。
- **介面精簡（`app.py`、`model_tracking.py`）**：移除「穩健（完整確認）」切換固定採 `積極（提早確認）`、非選擇權頁移除重複「來源時間」；新增 `ModelTracker.index_recent_trades` 並將「最近三筆短波模型交易」改為「最近五筆模型交易」移至 `預計進場口數` 下方。
- 驗證（定向，未跑全套 pytest）：`py_compile`、`ruff check --select=E9,F63,F7,F82` 通過；`tests/test_index_ig7.py`、`tests/test_index_ig6.py`、`tests/test_index_policy.py`、`tests/test_index_background.py`、`tests/test_operation_model_tracking.py` 共 `118 passed`。全套測試交由 PR GitHub Actions CI；正式環境重新部署與盤中實測待驗收。

## 2026-12-24 Streamlit 經常性崩潰穩定化（PR #199）

- 程式基準：`114f708`（PR #199，自 `main` `a3baa00` 分支）；合併 commit `340eeb7`（2026-12-24 11:46 Asia/Taipei）。
- 內容：重型模組延遲載入（yfinance/twstock/pdfplumber/fitz）、隱藏分頁以 `.open` 閘控、快取與共享暫存設上限、突發執行緒池限縮、Pandas 3 `resample('M')`→`'ME'`、Shioaji callback 例外隔離、ModelTracker SQLite WAL 定期 checkpoint 與字典上限、websocket 壓縮。未變更交易／策略邏輯、`google_apps_script.gs` 與 Google Sheet。
- 驗證：CI run 51501920280 Python 3.12（9m12s）／3.14（8m34s）全數通過；AppTest 未登入 Tab1 四次重跑 RSS 約 363–497 MB → 272–355 MB、耗時減 45–64%、執行緒 15→6。新增 `tests/test_streamlit_stability.py`。
- 狀態：Streamlit Cloud 重新部署與實機穩定度 待部署／待驗收。

## 2026-12-24 Google Sheet 股票還原／同步卡在 12/22 修復

- 功能程式基準 `f97fe32`，基準 `main` `54377e8`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 `google_apps_script.gs`、Google Sheet 結構／歷史交易資料、`index_policy.json`（維持 `IG6-33c6aca0`）或策略進出場邏輯。
- **Apps Script 唯讀核對結論（無須重新部署）**：正式部署第 21 版（`.../21`）與倉庫 `google_apps_script.gs`（`c34ce4d`，PR #185）一致；線上 `app_cache`（4,178 列）確認 `dividend_calendar`（`2026-12-24T02:14:12+08:00`）與 `model_day:20261224`／`model_patch:20261224`／`model_index:202612`／`strategy_signals`（`2026-12-24T03:41:59+08:00`）持續正常寫入。
- **線上快取稽核**：`stock_strategy`（第 4161–4163 列）停留在 `2026-12-23T13:34:06.500469+08:00`（`119,531` 字元，`all_candidates` 2,236 筆占 `73.8 KB`），內含 `2026/12/22` 股票快照、`2026-12-22` 當沖排名、`2026-12-18` 波段排名與 `2026/12/21` 注意／處置名單；`futures_strategy`（第 377 列）停留在 `2026-12-08T09:21:22.537556+08:00`。
- **Python 端修復**（`stock_cache_guard.py`、`app.py`、`tests/test_stock_date_restore.py`、`docs/MAINTENANCE_REFERENCE.md`）：
  - 放寬 `stock_strategy`／`futures_strategy` 讀寫逾時至 `18s`／`20s`／`25s`／`30s`；`_fetch_remote_scope` 對兩者支援最多 3 次嘗試（`timeout > 14` 時單次上限 `14s`）；`_save_remote_scope` 對兩者遇 `error_code == 'busy'` 自動重試最多 2 次（`0.75s`、`1.5s`）。
  - 新增 `RemoteScopeCache` 取代 `_fetch_remote_scope_cached` 的 `@st.cache_data`（僅快取成功結果 60s，不快取讀取錯誤）；`dispatch_postclose_sync` 失敗退避由固定 `900s` 改為漸進式 `30s → 60s → 120s → 240s → 300s`。
  - 新增 `compact_stock_candidates`（保留前 300 筆 `upload` 候補與全部 `search` 項目），並於 `save_data_cache`／`merge_postclose_scope` 移除 `_scope_updated_at`。
  - `restore_stock_quick_search` 於本機非空但雲端交易日／時間較新時升級還原，並於未替換表格時合併較新 `strategy_ranking_snapshots` 與 `market_risk_data`；刪除／復原忽略／清除或儲存手動備註補呼叫 `touch_stock_data_timestamp()`。
  - `fetch_stock_data_raw` 未指定 `strategy_target_date` 時改以 `latest_completed_stock_trading_date()` 檢查 `history_ready`，避免主來源僅回傳舊日時略過 `twstock`／Yahoo 備援。
  - `render_stock_strategy_controls`（設定 `gsheet_api_url` 時）顯示策略日／來源／同步狀態，並新增「☁️ 從 Google Sheet 還原」與「☁️ 立即同步至 Google Sheet」。
- 驗證：`python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 與 `python3 -m py_compile *.py` 通過；本機 `pytest -q -n auto --ignore=tests/test_model_tracking.py` `1,124 passed`（含新增 6 項回歸測試；`tests/test_model_tracking.py` 僅既有慢磁碟逾時抖動 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]` 失敗，單獨重跑亦逾 `release.wait(10)`，未更動 `model_tracking.py`）。[PR #198](https://github.com/TsunaXX/Stock-app/pull/198) 於 2026-12-24 09:32:35（Asia/Taipei）合併至 `main` `c9c6161`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51481750802) Python 3.12（`541.39s`）、3.14（`358.92s`）各 `1,179 passed`。
- **待辦／待驗收**：Streamlit Cloud 執行版本更新**待部署／待驗收**；線上 Google Sheet `stock_strategy` 仍維持 `2026/12/22`，須於部署後執行一次「📥 官方週轉率排行＋執行分析」（或「📊 重抓日 K 並計算策略指標」＋「☁️ 立即同步至 Google Sheet」）覆寫雲端快照後跨裝置核對。

## 2026-12-24 日線／15 分 K 持倉方向與最新背景顯示對齊修復

- 功能程式基準 `f936efb`，基準 `main` `6fd483c`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 `google_apps_script.gs`、Google Sheet 結構／歷史交易資料、`index_policy.json`（維持 `IG6-33c6aca0`）或策略進出場邏輯。
- 針對截圖「`建議做空｜可快進快出` 卻顯示多方目標 `40,031` 與停損 `36,779`」修復（`app.py`）：
  - 根因：先前已有模擬持倉中的 `偏多` `日線／15分K` 模型單（`37,614`，原停損 `36,779`／原目標 `40,031`）直接覆寫下方指標卡，但上方區塊標題、`進場確認` 與底部 `15 分 K` 狀態列仍沿用最新轉向的 `偏空` 背景。
  - 修正：新增純函式 `resolve_main_index_plan_display` 並於渲染 `日線費波撐壓 × 15 分 K 確認` 前呼叫。若存在持倉中 `main_model`，標題改為 `沿用已進場做多｜模擬持倉中`（或做空）並匹配持倉顏色與原點位；當最新背景與持倉反向時，`進場確認` 另列最新參考點位（`參考進場／停損／目標`）且底部狀態改顯示反向警告，說明須待原部位結案才會建立新計畫。無持倉或僅有反向未成交 `等待進場` 單時維持原即時方向與點位。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；定向測試 `tests/test_index_ig6.py`、`tests/test_market_automation.py`、`tests/test_core_calculations.py` `263 passed in 365.11s`（含新增 4 情境單元測試 `test_main_15m_plan_display_aligns_header_and_targets_with_held_position`）。[PR #197](https://github.com/TsunaXX/Stock-app/pull/197) 於 2026-12-24 00:11:38（Asia/Taipei）合併至 `main` `e359107`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51376504735) Python 3.12（`372.94s`）、3.14（`416.96s`）各 `1,173 passed`。正式站重啟更新與畫面顯示**待驗收**。

## 2026-12-23 微台 IG6 雙週期 15 分趨勢與 EMA5 跨棒比較修復

- 功能程式基準 `c77a578`，基準 `main` `1644510`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 `index_policy.json`（維持策略標籤 **`IG6-33c6aca0`**）、`google_apps_script.gs`、Google Sheet 結構／歷史交易資料或既有 `IG1`–`IG5`／`SD2`–`SD7`／`FD2` 行為。
- 針對截圖回報 `觀察中｜等待 5 分 EMA 與 15 分 K 同向`（同時線上雲端紀錄仍為舊版 `IG6-22a67e3c`，尚未載入 PR #195 之 `IG6-33c6aca0`）與後續 `等待前根 5 分 K 與點位站離 EMA5` 修復 3 項根因：
  - **15 分 K EMA 趨勢與換棒邊界容忍**（`app.py:get_futures_intraday_state`、`short_wave_v4.context`）：新增同盤 `ema_fast`（5）／`ema_slow`（10）／`trend_direction`（`偏多`／`偏空`／平盤 `None`），並將 `TMF` 15 分 K 過期檢查由 `16` 分放寬至 `17` 分避開左標記換棒誤 blackout；`short_wave_v4.context` 同時接受單根 `is_up_bar`/`is_down_bar` 或 `trend_direction`，避免趨勢中整理／十字 15 分 K 誤擋發布。
  - **5/15 分同步轉向自動切換**（`app.py:calculate_operation_snapshot`）：`micro_plan=True` 且即時資料新鮮時，若 5 分 EMA 與 15 分方向一致轉向對側且未被「禁止追多／禁止追空」阻擋，自動切換 `short_wave_direction` 並重算短波點位。
  - **EMA5 同棒基準比較與即時突破站離**（`app.py:calculate_short_wave_plan`、`app.py:prepare_short_wave_spec`）：`precise=True` 輸出 `previous_ema_fast`；`IG6` 將 `previous_close` 改與 `previous_ema_fast` 比較（避免當根急拉拖高即時 `ema_fast` 誤擋前根收盤），且 `entry` 或即時價任一側達 `min_clear` 即放行。`IG5` 維持原行為。詳見 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；10 支定向測試通過（`tests/test_index_ig6.py` 含 6 項新增案例 `24 passed in 20.31s`）；本機全套 `python3 -m pytest -n auto -q` `1,170/1,172 passed`（2 筆為既有本機 VM SQLite `release.wait(10)` 抖動 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]`）。[PR #196](https://github.com/TsunaXX/Stock-app/pull/196) 於 2026-12-23 20:10:30（Asia/Taipei）合併至 `main` `bec4e49`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51327473776) Python 3.12（`339.49s`）、3.14（`330.71s`）各 `1,172 passed`。正式站重啟更新至最新 `main`（顯示 `IG6-33c6aca0`）與夜盤實盤進場**待驗收**。

## 2026-12-23 微台 IG6 進場死鎖修復與 15 分 K 可達區間對齊

- 功能程式基準 `c7e533d`，基準 `main` `84306ef`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 `google_apps_script.gs`、Google Sheet 結構／歷史交易資料或既有 `IG1`–`IG5`／`SD2`–`SD7`／`FD2` 行為，維持 `short_chase_r: 0.15` 不變。新策略標籤 **`IG6-33c6aca0`**（升級自動淘汰舊待進場並保留既有持倉）。
- 針對 PR #194（`IG6-22a67e3c`）後夜盤 `16:01–18:26+` 唯讀查證確認的 6 項根因修復：
  - **三連敗 60 分盤整死鎖**（`short_wave_v4.cooldown`）：`IG6` 在 `count >= 3` 且滿冷卻（同向 `360s`／反向 `30s`）與新完成 5 分 K 後，允許 `短波雙週期同向` 且 `60 分 K == '盤整'` 放行（逆向／缺資料仍阻擋；`IG5` 維持嚴格三週期共振）。
  - **發布前追價過早阻擋**（`app.py:prepare_short_wave_spec`）：`IG6` 未發布候選改於偏離 `>= 0.50R` 才跳過發布，`2 跳 .. < 0.50R` 仍發布並標記 `發布已過價` 走回測守價驗證。
  - **停損上限過緊**（`index_policy.json`、`app.py`）：`max_short_risk_points` 由 `35` 調升至 `45`（UI 說明文字預設值同步更新為 `45`）。
  - **`已守價` 黏著、微幅晃動保留計時與 15 秒冷門窗格**（`index_policy.confirm`、`short_wave_v4.night_confirmation`）：`IG6` `published_past` 達 `已守價` 且 `delta >= tick` 不再逾時退回 `等守價`；`hold_window` 與 `IG6` `night_confirmation` 放寬至 `15s`（`IG1`–`IG5` 維持 `5s`）；2 秒停留內 `+2 → +1` 不重置 `proof['時間']`。
  - **小風險追價下限**（`index_policy.short_chase_distance`、`model_tracking.py`）：`IG6` 短波追價距離取 `max(risk * 0.15, 3 * tick)`，同步套用於 `entry_quality_reason`、`executable_entry_band`、`advance` 與 `追價界線`，避免 `risk <= 13` 點與 `night_confirmation`（`>= 2*tick`）互鎖。
  - **`日線／15分K` 可達區間對齊**（`app.py:index_operation_model_specs`）：`max_15m_gap` 由 `max(150.0, atr * 0.35)` 調至 `max(250.0, atr * 0.65)`，對齊 `evaluate_trade_entry_state` 積極模式 `0.60 * ATR` 進場區（仍過濾 `700+` 點不可達單）。詳見 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；更新 `tests/test_index_ig6.py`（`18 passed`），定向指數測試 `153/155` 後修正新測試目標距（`22 → 30` 點以滿足扣成本淨 RR ≥ 1）通過；本機全套 `python3 -m pytest -n auto -q` `1,163/1,166 passed`（3 筆平行負載 SQLite 時序逾時單獨重跑 `3 passed in 20.67s`）。[PR #195](https://github.com/TsunaXX/Stock-app/pull/195) 於 2026-12-23 18:50:36（Asia/Taipei）合併至 `main` `1c9af95`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51312470326) Python 3.12（`322.65s`）、3.14（`351.87s`）各 `1,166 passed`。正式站重啟更新與夜盤實盤進場**待驗收**。

## 2026-12-23 微台 IG6、股期 SD7、15 分可達過濾與短暫缺口保利執行（P1）

- 功能程式基準 `d65fa1a`，基準 `main` `1693dea`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。依使用者指示，**不採用**「連 2 敗限制當日同向再進」；未更動 `google_apps_script.gs`、Google Sheet 結構或歷史交易資料，既有 `SD2`–`SD6`、`FD2` 與 `IG1`–`IG5` 行為隔離保留。
- **第一批 — 指數操盤室 `IG6`（`index_policy.json` `revision: 6`／新策略標籤 `IG6-22a67e3c`）**：修復 `short_wave_v4.cooldown` 在 `count >= 3` 跳過冷卻秒數的錯誤（IG6 同向 `180/300/360s`、IG5 同向 `180/300/300s`、反向 `30s`，保留新 5 分 K 與三週期共振條件）；`index_policy.confirm` 對 `發布已過價` 新增 `short_min_confirm_seconds: 2` 守價停留秒數；`calculate_short_wave_plan(precise=True)` 改讀前根完整 5 分 K（`iloc[-2]`）計算 `volume_ratio` 並將目標距離上限設為 `1.8R`（維持 `get_cached_short_wave_plan` 回測時目標價不變）；`prepare_short_wave_spec` 阻擋停損逾 `35` 點或已逾 `0.15R` 追價上限的未發布候選；`short_floor` 更新為共振 `0.50R→-0.45R`（縮減風險）／`0.70R→保本+1跳`／`0.85R→0.30R`／`1.10R→0.60R`／`1.35R+→peak-0.45R`，非共振 `0.45R→保本+1跳`／`0.70R→0.25R`／`0.95R→0.55R`／`1.25R+→peak-0.45R`；`add_simulation` 對 IG6 短波停用 `攤平` 且 `加碼` 須 `MFE >= 1.0R` 與保本以上保護價。
- **第一批 — 股期戰略室 `SD7`（`-sd7-rr12`）**：`stock_day.pullback_setup` 收緊均價距離上限至 `max(3*tick, min(0.25*atr, 0.015*vwap))`，`pullback_setup`／`orb_failure_setup` 皆阻擋逆日 `MA5` 延伸逾 `5%` 之反向單；`stock_day.retry_reason` 將 `停損`、`突破未守穩`、`假突破快砍`、`動能反轉` 皆納入冷卻（首敗 `180s`、連敗 `300s` 並重驗結構，**不設當日同向次數上限**），`model_tracking.py` 同步累計 `連續停損`；`SD7` 回測／反轉型 `weakness` 要求逆走達 `0.35R` 或失守 VWAP 才觸發 `突破未守穩`；`floor_distance(..., staged_v7=True)` 新增 `0.70R→max(cost, 0.20R)` 中階鎖利。
- **第二批與項目 4（P1）**：`index_operation_model_specs` 過濾現價距進場價逾 `max(150.0, 0.35*atr)` 的 `日線／15分K` 候選；`model_tracking.event` 原地合併尾段連續 `等待進場` 且無缺口證據之交替原因；`shioaji_auto_stream_stalled` 納入指數操盤室活躍判定（維持 `120s`）；`monitoring.repair_subscriptions` 對靜默逾 `60s` 的活躍指數基準契約（`TXF/MXF/TMF/IX0001`）執行節流重訂；`held_model_quotes`／`model_tracking_samples` 於連線健康、訂閱活躍且今日無新成交（`age > 30` 或 `cursor == after` 且 `age >= 15s`）送出 `等待新成交` 心跳維持 `index_monitors` 租約；`SD7` 與 `IG6` 持倉於短暫缺口恢復後依連續成交更新之 `恢復參考保價` 實際執行保護出場（標記 `恢復保利出場=True`、保留 `資料缺口=True` 排除正式績效，虧損側 `縮減風險` 記停損、獲利側記保利）。詳見 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；新增 `tests/test_index_ig6.py` 與 `tests/test_stock_sd7_and_recovery.py`，並鎖定舊版 fixture（`test_index_ig5.py`、`test_index_policy.py`、`test_short_wave_night.py`）；定向驗證 `69 passed`（另 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry` 單獨重跑 `2 passed`）；本機全套 `pytest -n auto -q` `1,162/1,164 passed`（2 筆失敗為既有本機 VM SQLite 寫入逾時抖動 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]`）。[PR #194](https://github.com/TsunaXX/Stock-app/pull/194) 於 2026-12-23 15:52:33（Asia/Taipei）合併至 `main` `73e073c`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51278721354) Python 3.12（`488.38s`）、3.14（`319.56s`）各 `1,164 passed`。正式站執行版本及盤中／夜盤實盤待驗收。

## 2026-12-23 股票盤中參考錨定與 Google Sheet 錯誤日期防護

- 功能程式基準 `62b7658`，基準 `main` `ba39cd2`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 `google_apps_script.gs`、Google Sheet 結構或歷史交易資料。
- 盤中參考固定錨定（`stock_intraday_reference.py`、`app.py`）：修正 `render_stock_auction_prices`（不再傳入 `min(or_low, close)`／`max(or_high, close)`）、`reference_prices`（完成分 K 高低不再被最新成交拖動）與 `local_reference`（不再無條件以 `move(price, sign)` 追價）；`stock_gap_reference` 於價格越過區間邊界後依序錨定固定開盤區間（近邊界突破或邊界回測）、尚未觸及的完成分 K 邊界或均價回測，`local_reference` 改採同日結構價位優先／固定 `ATR/4` 等距價帶後備。驗證 `2464 盟立` 空方在 `180 → 179.5 → 179` 皆固定於 `進 182`（`gap=True` 固定於 `進 183`），維持不觸發提醒與成交。
- Google Sheet 唯讀稽核與錯誤日期防護（新增 `stock_cache_guard.py`，接線至 `app.py`）：唯讀核對確認 `2026-12-23 08:45:35`（手動重抓官方排行前）曾還原 `2026-12-18` 的 6 檔名單，且線上 `stock_strategy` 仍殘留舊版 `swing` 排名（`2026-12-18`）、`market_risk_data`（`2026/12/21`）、`independent_analysis['stock']`（`2026/12/08`）與可跨日殘留的 `_daytrade_*`／`_quote_time` 欄位（`工作表1` 為舊版未使用分頁，Apps Script 僅讀 `app_cache`）。已於程式端補齊 `stock_data`／`target_date`／官方 `stock_source_date` 交易日優先序與防跨日混併、`save_data_cache` 本機鎖保護與排名／風險合併、`_merge_data_cache_payload` 保留 `market_risk_data`、`build_postclose_job` 過期風險重抓、`load_data_cache` 清除前日殘留盤中暫態並復原 `_strategy_close`，以及主表過期警告、`5日線價差` 日期防護與 `swing` 落後日期提示。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；定向測試（含新增 `tests/test_stock_date_restore.py`、`tests/test_stock_auction_reference.py` 與更新 `tests/test_stock_sd5.py`）`100 passed`；本機全套 `pytest -n auto -q` `1,130/1,132 passed`（2 筆失敗為既有紀錄的本機 VM SQLite 寫入耗時抖動 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]`，單獨重跑 `test_model_tracking.py` 為 `54/55 passed`）。[PR #193](https://github.com/TsunaXX/Stock-app/pull/193) 於 2026-12-23 10:58:05（Asia/Taipei）合併至 `main` `19ebd0c`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51231781200) Python 3.12（353.96s）、3.14（436.13s）各 `1,132 passed`。正式站執行版本、盤中實盤及下次盤後自動修復舊 `swing`／`market_risk_data` 待驗收。

## 2026-12-22 微台短波 5 分 K 覆盤與 IG5 升級

- 功能程式基準 `9b015fa`，基準 `main` `7538c79`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 Apps Script、Google Sheet 結構、歷史交易資料、`15/60 分 K` 或股期當沖規則；既有 `IG4` 持倉續用原快照，舊待進場隨升版退場。
- 覆盤摘要（2026-10-13～2026-12-23 Google Sheet 唯讀核對 1,767 筆 `短波5分K`，230 筆完整驗證平倉，IG1～IG4 缺口率 0/106）：全紀錄勝率 47.0%、淨損 -10,748 元（原始優勢 +1,950 元遭滑價 -4,600 與費稅 -8,098 吞噬）；其中 `IG1` 為唯一正報酬版本（52 筆，勝率 53.8%，+1,118 元，PF 1.23），`IG4` 勝率 52.0% 卻因保利均賺崩至 +24.9 元而淨損 -1,470 元。反事實篩檢（現代 v5 157 筆基準 -3,788 元、2/5 正日）顯示疊加站離 EMA5、雙週期同向、同向冷卻與 0.15R 追價後翻正至 +2,610 元（64 筆，PF 1.43，4/5 正日），再排除發布即過價秒追達 +4,216 元（42 筆，PF 2.31，4/5 正日，尚未計入分段保利改善）。
- 涵蓋（`index_policy.json` `revision: 5`／`IG5-`）：5/15 分同向與 EMA5 淨空（`>= max(2.0, 0.08*ATR)` 及前根收盤同側，`get_cached_short_wave_plan` 拉回保留淨空）；同向失敗冷卻（1 敗 180s／2 敗 300s 並等新 5 分 K，反向 30s，3 敗須三週期共振，發布與寫入端同步）；追價收緊至 `0.15R`；`發布已過價`（`>= 2` 跳）強制回測收復守價；取消 IG5 兩筆 `0.40R` 刮痧護本並啟用單調分段鎖利（共振 `0.75R→保本+1跳／1.00R→0.40R／1.30R→0.70R／1.55R+→peak-0.55R`；非共振 `0.45R→保本+1跳／0.90R→0.40R／1.25R→0.70R／1.50R+→peak-0.50R`）。詳見 `docs/MAINTENANCE_REFERENCE.md`。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；`tests/test_index_ig5.py` 13/13 通過；`tests/test_index_ig2.py` 27/27 通過；本機全套 `pytest -n auto -q` 1,111/1,113 通過（唯一失敗為既有紀錄的 VM SQLite 寫入耗時逾 `release.wait(10)` 抖動項目 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False/True]`，單獨重跑亦逾 `release.wait(10)`）。[PR #192](https://github.com/TsunaXX/Stock-app/pull/192) 於 2026-12-22 22:07:49（Asia/Taipei）合併至 `main` `85ee948`（新策略標籤 `IG5-aeff1e28`）；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/51075858084) Python 3.12（485.02s）、3.14（434.85s）各 1,113 項全數通過。正式站執行版本及夜盤實盤待驗收。

## 2026-12-22 股期戰略室盤中策略升級（SD6／FD2）

- 功能程式基準 `3527b81`，基準 `main` `414ca32`；前次回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動 Apps Script、Google Sheet 結構或歷史交易資料；`SD2`–`SD5` 與舊版期貨紀錄以版本尾碼（`-sd6-rr12`／`-fd2`）隔離保留。
- 涵蓋：`market_automation.vwap_guard` 新增向後相容回測帶欄位；股票 `SD6`（`VWAP回測轉折`、`開盤假突破反轉`、健康分 K 靜止分鐘容忍、日 ATR 乖離與處置／注意硬阻擋分離、逆大盤收緊、信心分調整、2-tick `假突破快砍` 與強化分段保利）；期貨 `FD2`（新增 `futures_day.py`：`期貨VWAP回測承接`、`開盤假突破反轉`、`結構壓縮突破`、漲跌停貼近均價救援 `vwap_pullback_rescue`、逆大盤突破否決、價差逾 3 跳阻擋、12 分逾時重估、2-tick `假突破快砍`、強化分段保利與停損後 60 秒冷卻）。
- 驗證：`python3 -m py_compile *.py` 與 `python3 -m ruff check *.py tests --select=E9,F63,F7,F82` 通過；`tests/test_intraday_sd6_fd2.py` 22/22 通過；11 支定向回歸測試（`-n auto`）417/417 通過。本機全套 `pytest -n auto -q` 1,099/1,100 通過（唯一失敗為既有紀錄的 VM SQLite 負載抖動項目 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry[False]`；單獨重跑 `-k` 該項 1/2 通過）。[PR #191](https://github.com/TsunaXX/Stock-app/pull/191) 於 2026-12-22 11:54:08（Asia/Taipei）合併至 `main` `e40daf6`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50966100719) Python 3.12（358.04s）、3.14（364.87s）各 1,100 項全數通過。正式站執行版本及盤中實盤待驗收。

## 2026-12-22 盤中稽核補強（11 項）

- 功能程式 `43027b6`，基準 `main` `82e8836`；回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）保留不變。未更動策略進場門檻、歷史交易或 Google Sheet 結構。
- 涵蓋：修正 `fetch_history` `.dt.tz_localize(None)`；半途啟動累加器標記首分缺口並嚴格驗證 Case A/B 守恆；換分鐘定型尾秒成交；`_stream_store_snapshot` 保護當日 `stream` 時間與來源；統一 `-2s..30s` 時鐘微偏至指標、模型、監控與漲跌停顯示；比較日近 5 分零量標記 `比較量`／`缺比較量`；09:15 承接排除壞比較日並繼承不可變靜止集合；期貨夜盤跨午夜交易日鍵與互斥鎖；取消訂閱清理 `stock_minute_bars`；單事件補抓計數重置與 `分K診斷` 摘要；CI `ruff`／`py_compile` 擴至 `*.py`。
- 驗證：`py_compile *.py` 與 `ruff check *.py tests --select=E9,F63,F7,F82` 通過；`tests/test_stock_history.py` 30/30 通過（含新增 10 組回歸測試）。本機全套 `pytest -n auto` 1,076/1,078 通過（2 項未修改的 `test_slow_cloud_does_not_block_ordered_local_evidence_or_retry` 因本機 VM SQLite 寫入耗時逾 `release.wait(10)`）。[PR #190](https://github.com/TsunaXX/Stock-app/pull/190) 於 2026-12-22 03:58:25（Asia/Taipei）合併至 `main` `21700a2`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50884767620) Python 3.12（421.39s）、3.14（396.06s）各 1,078 項全數通過。正式站執行版本及實盤待驗收。

## 2026-12-22 股票盤中缺資料修復（P0+P1）

- 功能程式 `ca781c7`，基準 `main` `20e3fcd`；已保留回退分支 `backup/pre-intraday-p0p1`（`20e3fcd`）。未更動策略進場門檻、歷史交易或 Google Sheet 架構。
- **P0**：新增獨立每分鐘股票成交累加器 `stock_minute_bars`（不受 `model_tick_buffers` 啟動時機與 4096 上限限制，走 `aliases`）；區分無成交靜止分鐘與真缺棒（依總量守恆、累加器或券商補抓確認，不補造零量棒，健康分 K 近五分量比允許靜止分鐘計 0）；自癒過期當下分鐘疊加造成的 `核對累積量` 異常。
- **P1**：拆開股票／期貨分 K 背景池；依交易日曆初始回溯 4 個交易日；09:15 切換 `formed` 沿用歷史比較日只抓當日；09:00–09:02 空回傳退避 15 秒；過濾 `snapshot_seed`；允許 `-2s..30s` 時鐘微偏；09:00–09:15 快照後備支援晚開盤標的；連線正常但逾 30 秒無新成交另標 `待新成交`（仍阻擋新進場）。
- 驗證：`py_compile` 與 Ruff（`E9,F63,F7,F82`）通過；定向測試 `tests/test_stock_history.py` + `tests/test_stock_auction_reference.py` 共 55 項通過（含新增 7 項 P0+P1 行為測試與 Streamlit AppTest）。[PR #189](https://github.com/TsunaXX/Stock-app/pull/189) 於 2026-12-22 03:14:28（Asia/Taipei）合併至 `main` `af2f391`；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50876755952) Python 3.12、3.14 各 1,068 項全數通過。正式站執行版本及盤中實盤待驗收。

## 2026-12-21 股票漲跌停五檔與復撮參考

- 程式 adf79f8，基準 main 2af8950。股期戰略室的股票當沖主表與獨立分析共用 Quote v1，以同筆五檔核對漲跌停市價鎖單，區分疑緩撮試撮漲跌停與末筆價。復撮回測點位僅供參考，試撮及純委託簿更新不算新成交。
- 55 項含 Streamlit AppTest 通過。另以 Shioaji 1.7.8 核對欄位及 35 項合成輸入。[PR #188](https://github.com/TsunaXX/Stock-app/pull/188) 11:12:46 合併至 main 3104b51。本機完整 1,061 項通過（48 個棄用警告），[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50718594092) Python 3.12、3.14 各 1,061 項通過。11:13:01 Chrome 正式站串流 7/7，待同步 0，未見四種事件。盤中未強制重啟。實盤市價編碼、緩撮原因及正式站執行版本未核對。

## 2026-12-21 股票末筆成交與試撮辨識

- 功能 affca8a。主表及獨立分析依交易日上下限標明末筆漲停／跌停。超過 30 秒無成交且有更新的有效盤中試撮時顯示可能緩撮，13:25 後另列收盤集合競價。保留參考計畫，不推定委託簿鎖死，不用試撮價認列成交。
- [PR #187](https://github.com/TsunaXX/Stock-app/pull/187) 10:42:54 合併至 d95521d。本機跨版執行有一項測試未載入 calculate_limits，同版重跑 87 項通過（含 17 項顯示測試）。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50715125093) Python 3.12、3.14 各 1,043 項通過。正式站未強制重啟，待盤中驗證。

## 2026-12-21 股票早盤分 K 與計畫銜接

- 基準 main ed7e37b，功能 d14fb65。主表及獨立分析先驗證既有成交序列再補棒，歷史比較量缺漏時使用最近兩個完整交易樣本。維持既有原始與淨風報比、追價、風控及成交證據要求。
- 初驗 83 項含股票歷史、盤中型態、顯示與 SD5。[PR #186](https://github.com/TsunaXX/Stock-app/pull/186) 10:22:08 合併至 730cdad。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50712883437) Python 3.12、3.14 各 1,039 項通過。10:22:23 正式站仍在監控，未強制重啟，執行版本及新版開盤效果未核對。截圖缺少逐筆資料，無法反推每檔在畫面當時是否應成交。

## 2026-12-20 模型交易分日同步 P0／P1

- 程式 c34ce4d，基準 main 297031e。已先複製整份試算表及驗證三個月的本機壓縮備份。未調整策略與勝率公式。
- Node 模擬試算表回放核對 2,007 筆。冷讀 156.47 → 4.32 MB，單筆寫入及回讀的儲存端寫入約 85.58 → 0.15 MB。此為本機重播，未對正式資料寫入測試交易。
- 年月索引相容、日期切換與回讀測試見 tests/test_model_daily.py。部署順序見維護文件。本機原預設 pytest 路徑因 WinError 5 無法存取，使用獨立暫存目錄重跑 1,035 項全通過。[CI 3.12／3.14](https://github.com/TsunaXX/Stock-app/actions/runs/50578375415) 通過。
- 正式 HTTP 回應合計 156,472,461 bytes／73.48 秒 → 4,316,258 bytes／34.51 秒（含本機入庫 34.75 秒）。未異動僅索引 1,444 bytes。另查 11/11 仍約 21.52 MB／28.28 秒，保留舊有進場證據。正式 2,007 筆非事件欄位與備份一致，另抽驗 6 筆封存原始事件。
- 舊常駐程序轉換首次對照歷史 460.8 秒，確認排隊與待同步歸零才重啟。正式站新程序首次 41.9 秒，例行 9.7 秒，待同步 0。Chrome 今天切至下個開盤日約 1.12 秒顯示 98 筆。單次樣本，無保證上限。待下次開盤新交易寫入、跨裝置併發與長時間負載確認。

最後來源核對：2026-12-24（Asia/Taipei）。功能發布與執行版本各自以 GitHub 和 Streamlit 實際狀態為準。

| 欄位 | 已核對內容 |
| --- | --- |
| 專案識別 | stock-app |
| 主要倉庫 | TsunaXX/Stock-app |
| 備份倉庫 | XTsunaX/Stock-app；本檔不代表備份已完成最新同步 |
| 開發分支 | `main`（回退基準 `54377e8`；前次回退分支 `backup/pre-intraday-p0p1` @ `20e3fcd`） |
| 最近功能程式基準 | `f97fe32`（PR #198 合併至 `main` `c9c6161`；策略標籤維持 `IG6-33c6aca0`） |
| 正式 Release | 本次未建立 Release |
| 正式部署版本 | Streamlit Cloud 執行版本：未知／未核對（前次既有紀錄：2026-12-20 12:13:06 更新）。Apps Script 正式部署：第 21 版（`.../21`），2026-12-24 唯讀核對與倉庫 `c34ce4d` 一致且線上 `app_cache` 持續寫入 `model_day:20261224`／`dividend_calendar`。 |
| 電腦本機版本／未提交修改 | 未知／未核對（此次已同步推送至 GitHub `main`） |

## 當前結果

- 2026-12-19 微台夜盤監控修復，基準 035f8d4。限制慢速工作額外退避、成交量驗證緩衝重建、延遲逐筆優先回放，缺證據才走原有券商查詢流程。[PR #184](https://github.com/TsunaXX/Stock-app/pull/184) 12:30:04 合併。本機及 [CI](https://github.com/TsunaXX/Stock-app/actions/runs/50441599118) Python 3.12／3.14 各 1033 項通過，含新增 11 項。未改歷史資料，未主動重啟。正式站執行版本、實際券商回傳與夜盤待驗收。

- 2026-12-19 微台短波 IG4，從 main c10519f 開發。近價重試須守價，兩筆連續浮盈達 0.4R 嘗試護本。[PR #183](https://github.com/TsunaXX/Stock-app/pull/183) 11:46:49 合併。本機完整回歸與 [CI](https://github.com/TsunaXX/Stock-app/actions/runs/50437549099) Python 3.12／3.14 各 1022 項通過，含新增 9 項。未重啟，執行版本及實盤成效未核對。

- 跨計畫獨立模擬 A2，兩筆確認、同量一次、加碼／攤平均價與提示，保留 A1。[PR #182](https://github.com/TsunaXX/Stock-app/pull/182) 2026-12-18 21:59:01 合併。本機完整回歸及 [CI](https://github.com/TsunaXX/Stock-app/actions/runs/50309161374) Python 3.12／3.14 各 1013 項通過，含報表 AppTest。未主動重啟，正式站執行版本、盤中提醒及手機版待驗收。

- 股票當沖 SD5／A1 將原計畫同向冷卻調至 60 秒，補強盤中參考，另列含成本的加碼及攤平配對。舊交易、正式績效及其他市場不變。[PR #181](https://github.com/TsunaXX/Stock-app/pull/181) 2026-12-18 20:50:43 合併。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50297584654) Python 3.12／3.14 各 991 項通過。本機完整跑測時收集 989 項全過，追加兩項後重跑 SD5 與模型報表 AppTest 共 21 項全過。另以合成交易核對版本選單與加碼配對。未重啟，正式站執行版本、手機及實際盤中成效待驗收。回退基準 0b3b08f。

- 忽略名單改以股號為選項值，顯示股名及股號。既有選股名稱優先於本機名稱表，名稱未知只顯示股號，補入證交所核對的 6614 資拓宏宇。編譯與名稱、取消勾選 AppTest 通過，[PR #180](https://github.com/TsunaXX/Stock-app/pull/180) 2026-12-18 18:40:40 合併；[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50277207273) Python 3.12／3.14 各 971 項通過。正式站執行版本及手機版待驗收。

- 2026-12-18 18:01:42（台灣時間）[PR #179](https://github.com/TsunaXX/Stock-app/pull/179) 合併至 main c6cdcf5。[GitHub CI](https://github.com/TsunaXX/Stock-app/actions/runs/50270739919) Python 3.12、3.14 各通過 970 項。正式站執行版本未核對，待驗收。

### 2026-12-18 盤後複核

- [PR #178](https://github.com/TsunaXX/Stock-app/pull/178) 12:13:59 合併至 main 19f8bbd。雲端回報支援增量讀取，正式站程序 SHA 未核對。16:37:42 側欄回讀驗證、待同步 0。整月與指定兩筆交易 ID 的內容和版本一致，未取得早上待同步的 ID。資通第二筆已記停利，缺口前狀態不足，保留缺口。下方為先前分階段紀錄。
- 本分支補強持倉契約、日期、首筆成交量、衝突及版本倒退檢查。兩組本機測試 121 + 172 通過，含模型頁、持倉交接、逐筆回放與同步。合成 1,581 筆、2 筆變動，模擬同步回應 77,582,893 → 98,205 bytes，本機單次 2.236 → 0.014 秒，不含網路。本次未手動重啟，未測線上新版本效能與真實缺口解除。

### 2026-12-18 Shioaji 缺口補驗擴至股票、期貨與指數期貨（本機，未部署）

- 共用有限額的背景逐筆驗證。股票戰略室、期貨戰略室、指數操盤室的當沖模擬結案，只有精確契約、時間順序、累積量與原進出場和保護狀態均相符才解除缺口；既有策略、即時進場和再進場限制不變。
- 期貨使用實體月份代碼及期交所交易日；夜盤跨午夜分兩段查同一交易日，跨交易時段、近月代碼、換月或證據不完整則不補。選擇權多腿、波段及無法重播指標的策略維持待確認。未做正式站實盤驗收。
- 資通（2471）已從永豐取得 10:22 至 11:06 的 1,050 筆資料；缺口前快照、成交時間重複的順序仍無法確定，未更動原紀錄。

### 2026-12-18 行情缺口與 Sheets 增量同步（本機，未部署）

- 本機工作分支 codex/gap-recovery-delta，以 ba6e81a 為基準；不影響正式站。
- 股票當沖僅從背景限次請求 Shioaji 歷史逐筆。要求保存缺口前模型狀態、出場成交錨點、逐筆順序與累積量相符；原策略重播須與原結案一致才解除缺口。未平倉、舊紀錄缺錨點或結案不一致維持待確認。
- Sheets 維持目前只上傳變動交易的批次寫入；新增版本連續且回讀一致時只下載變動交易。冷啟、跳版、舊伺服器或回讀不符均回退完整讀取。Sheet 底層仍為按月原子寫入，未改資料架構。1,581 筆合成資料中兩筆變動的回應由約 77.8 MB 減至約 98 KB，不代表正式環境的延遲。
- 2471 資通第二次模擬進場：本機無該筆模型紀錄或現成的 Shioaji 登入憑證；官方 CLI 查詢逾時，未取得可驗證逐筆證據，未回寫正式紀錄。

- [PR #176](https://github.com/TsunaXX/Stock-app/pull/176) 已合併，雙版本 CI 通過。股票主表和獨立分析有處置預告或處置風控時仍保留報價，能估算時列盤中參考，保留原有風控與成交驗證。12 項行情測試通過。[PR #177 CI](https://github.com/TsunaXX/Stock-app/actions/runs/50211140363) Python 3.12／3.14 各通過 946 項。
- 10:57:17 正式站主表已還原 6 檔，08:55–13:45 每 2 秒自動更新，7 項訂閱皆收到行情。核對新版試撮說明、盤中參考與報價待確認。重啟期間模擬持倉有行情缺口，維持待確認，不推測成交。雲端 10:54:39 回讀後待同步為 0，10:57:14 回讀後仍有 2 筆待同步。實際緩撮、處置預告與處置中分別同場驗收及獨立分析實盤仍待核對。

- [PR #175](https://github.com/TsunaXX/Stock-app/pull/175) 10:25:08 合併，Streamlit 10:25:12 接收，10:26 看見舊版說明，有持倉與待同步未重啟。將顯示計算獨立至 stock_intraday_reference.py，避免快取舊模組時無法取得新函式。18 項相關測試、編譯與 Ruff 通過。後續重啟與驗收見上。

### 2026-12-18 股票緩撮行情與缺棒參考

- 以 PR #174 恢復的開盤版為基準。股票主表和獨立分析保留末筆成交時間，盤中試撮另列。缺棒先用當日可用價格估算，再看完整日 K，僅供參考。股票與微台停損冷卻維持 180 秒及 30 秒。
- 本機 85 項相關測試與新增 8 項案例通過，另通過編譯及 Ruff。[PR #175 CI](https://github.com/TsunaXX/Stock-app/actions/runs/50208119086) 3.12、3.14 各通過 942 項。詳見 docs/MAINTENANCE_REFERENCE.md。

### 2026-12-18 微台 IG3

- 日夜盤短波新計畫共用鎖定五版、30 秒停損冷卻、兩筆成交與共振保利。15／60 分既有共用條件不變。見 tests/test_short_wave_night.py。
- 編譯、阻斷性 Ruff 與本機 83 項相關測試通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50171316355) Python 3.12、3.14 各通過 934 項。
- 2026-12-18 06:30 休市驗收：重啟前持倉及待同步均為零，重啟後永豐已登入、記錄新交易已恢復。06:29:46 雲端已回讀驗證，待同步 0，模型明細 147 筆。日夜盤即時觸發與績效待驗收。

### 2026-12-18 微台 IG2

- [PR #169](https://github.com/TsunaXX/Stock-app/pull/169) 更新 5／15／60 分 K 模擬。新計畫 IG2-3d8e2de8，舊倉依原快照。詳見維護參考及 tests/test_index_ig2.py。
- 本機 IG1／IG2 共 55 項測試通過。[PR CI](https://github.com/TsunaXX/Stock-app/actions/runs/50167627174) Python 3.12／3.14 各 932 項通過。編譯、阻斷性 Ruff、提醒 AppTest 通過。12/17 夜盤為改版依據，不能當成新版回測。

- 06:11:01 永豐已登入、記錄新交易已開，雲端已驗證、待同步 0。正式站 147 筆已還原，可操作性說明於 390px 換行正常。休市無即時契約時短波卡片顯示 0，待開盤確認卡片與報表對照、IG2 標籤、新計畫及重擬後雲端回讀。下一夜盤再驗證績效和行情連續性。

### 2026-12-17 微台 IG1

- 5／15／60 分 K 多空逆勢守價、突破失敗、共振保利及重複計畫控管。舊倉保留參數，新計畫依 index_policy.json 內容區隔版本。詳見 docs/MAINTENANCE_REFERENCE.md。
- 本機編譯、阻斷性 Ruff、28 項 IG1 測試通過。背景測試補齊方向、週期及條件快照後 16 項通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50033423263) Python 3.12／3.14 各 905 項通過。
- 18:51 前已匯出夜盤報表，重啟後原持倉、方向、停損及目標一致，保留原有行情缺口。18:54:09 已回讀驗證，尚有 4 筆待同步。永豐已登入、記錄開啟、每 2 秒更新。實際跨版出場、正式站參數熱更新與夜盤績效仍待驗證。


### 2026-12-17 微台多週期模擬與夜盤覆盤

- 原 5、15 分 K 可各自持倉。60 分 K 新增 H1，沿用最近完成棒、日線費波與原觀察點位，依微台逐筆、成本和追價限制獨立模擬。三週期共用串流與記錄開關。維持既有短波及其他模型版本。
- 15 分 K 提示改顯示「短線轉強｜暫停做空」。最近三筆短波補出場時間，未出場顯示「—」。
- 本機編譯、Ruff、三週期持倉與獨立出場測試、Streamlit 指數及選擇權頁面測試通過。補齊背景測試函式載入後本機 16 項背景測試通過，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50027639355) Python 3.12、3.14 各 877 項通過。
- 18:15:29 至 18:16:26 暫停新增記錄後重新載入頁面，未重啟伺服器。18:16:36 核對永豐已登入、記錄新交易已開啟、每 2 秒自動更新，三筆短波進出場時間正確顯示，60 分 K 模型已等待進場。當時側欄尚有 1 筆待同步，三週期實際同時成交仍待自然觸發。未變動短波重新發布及風控門檻。


### 2026-12-17 股票當沖 SD4（P0、P1）

- app.py、stock_day.py、model_tracking.py 更新收盤競價逾時、停損後新結構重驗、12 分鐘計畫期限、回測續攻與整理再突破、逆勢守價。維持選股、成本、追價與保護，回退 9c4726a。詳見維護參考與 tests/test_stock_sd4.py。
- 本機語法、Ruff 與 114 項相關測試通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/50011715586) Python 3.12／3.14 各 876 項通過。16:48:07 已確認指數操作計畫記錄開啟、永豐已登入、微台每兩秒更新，原七筆有效交易計數恢復、雲端已回讀且待同步零。切換期間未補造訊號。下個股市交易日核對收盤成交銜接及重估結果，尚無新版本實盤績效。

### 2026-12-17 行情完整性修復

- app.py 的股票分 K 載入、盤中更新與簡短提示，stock_history.py 的分鐘對齊、交易日檢查與限次修補。未改交易策略及逐筆確認。回退基準 0f9fe9e。
- 本機回歸 853 項通過，後增案例另跑 tests/test_stock_history.py 共 10 項通過，含 AppTest。靜態檢查通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49982289769) Python 3.12／3.14 各 856 項通過。[PR #165](https://github.com/TsunaXX/Stock-app/pull/165) 於 13:24:42 台北時間合併至 main d186e22。已隨 #166 重啟，待股票實盤驗收。下次以重連後逐分鐘資料與量比核對，避免盤中強制重啟。執行與下階段沿用環境預設，額度及重置時間未提供。

### 2026-12-17 股票當沖盤中順勢突破

新增 09:15 至 12:30 前開盤區間內的順向突破。沿用週轉率名單與既有風控。本機語法、Ruff、154 項回歸通過。合成多空情境共 160 組（5 組累積量、4 組近五分量、兩時段、兩種守價狀態），通過 75 分與有效點位檢查的由 10 增至 32，原 10 組保留。每組約 76／115 微秒，包含新增的點位與成本試算。非歷史回測。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49959357046) Python 3.12、3.14 各 846 項通過。[PR #164](https://github.com/TsunaXX/Stock-app/pull/164) 台北時間 10:34:59 合併至 main 86a30e8。盤中未強制重啟，正式站執行版本、新訊號成交率與扣費績效待驗收。

### 2026-12-17 股期名稱底色

主表與獨立分析使用交易狀態標示黃底，保留漲跌停優先順序。策略、進場判定與模型版本未變。相關回歸 132 項通過，補強過期行情後重跑底色測試 4 項通過，Ruff 通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49955373451) Python 3.12／3.14 各 844 項通過。[PR #163](https://github.com/TsunaXX/Stock-app/pull/163) 於台北時間 10:07:33 合併至 main 7c08531。未重啟正式站，實際執行版本及盤中底色待核對。

### 2026-12-16 股期監控、股票當沖 SD3 與主表還原

- [PR #162](https://github.com/TsunaXX/Stock-app/pull/162) 以 39c1796、973e5eb 調整同連線計時切換、監控逾時、參考保價與隨交易同步的診斷摘要。股票當沖保留進場條件，增加成交時指標、估損提示、動能管理與分段保本。詳見維護參考。
- 雲端主表與來源均為空的 legacy 版本，時間晚於上一份多段資料。確認冷啟動空表原可被當作新快照，未能辨識當次寫入工作階段。阻擋無意清空，保留手動清除；未回填缺失的收盤行情。
- 本機語法、阻斷性 Ruff、25 項定向與 94 項相關回歸（含 AppTest）通過。補強後另跑 13 項通過，測試範圍有重疊。124 組模擬進場比對均一致，六檔各 300 輪本機模型中位數 9.06→9.47 毫秒、P95 10.23→10.81 毫秒，未涵蓋正式站網路及前端。
- [PR CI](https://github.com/TsunaXX/Stock-app/actions/runs/49750950518) Python 3.12／3.14 各 843 項通過。正式站重啟前確認當天股期無持倉、夜盤查無紀錄、排隊和雲端待同步歸零。重啟後 16:24:56 雲端回讀驗證、待同步 0，重新選擇今天後模型歷史與缺口參考筆數和重啟前一致；空主表仍無可核對的完整備份。站台日誌顯示下午空表前曾重新啟動，並存在股票 scope 回讀逾時，未取得寫入者識別。待驗收：跨裝置重新載入新建主表、真實盤中連續性及多日績效。未重算歷史交易。

### 2026-12-16 純文字保護階段

- 14b5aba 移除三色圖標，股期表格、指數卡片與選擇權使用防、本、保及文字說明。本機編譯及 104 項測試通過，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49702215511) Python 3.12、3.14 各通過 831 項。確認模型持倉結案、排隊及待同步歸零後重啟。10:46 確認股票主表防、保均為純文字，已恢復每 2 秒背景更新與雲端回讀。「本」及指數卡片已用測試資料驗證，待正式行情出現。


### 2026-12-16 股期與指數持倉保護顯示

- 175e725 將股期表格、指數卡片及選擇權淨額區分為防、本、保。交易策略及歷史資料不變。[PR #160](https://github.com/TsunaXX/Stock-app/pull/160) 於台北時間 10:25:41 合併至 main e7fbe57。本機編譯與 104 項測試通過，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49700247900) Python 3.12、3.14 各通過 831 項。10:26 原分頁仍顯示舊標示，因盤中持倉待確認及雲端待同步，未強制重啟。正式站後續驗收見上方純文字版，手機顯示未核對。

### 2026-12-15 微台夜盤 r2

- 3f58c39 已分離結案卡片與即時候選，改善夜盤三次失敗後 60 分 K 盤整時重新規劃與反向確認。未回填舊紀錄。變更與回退見 docs/MAINTENANCE_REFERENCE.md。
- 本機編譯及 74 項針對性測試通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49555573167) Python 3.12、3.14 各通過 830 項。正式站在無持倉且待同步歸零後重啟，22:03:08 回讀驗證完成，已恢復每 2 秒更新及記錄。22:03:14 核對 60 分 K 盤整時能發布新計畫，超過追價限制時等待回測。多空反轉已做情境測試，實盤完整反轉與後續模擬成交待觀察。

### 2026-12-15 微台夜盤 n30 與監控

- 4d82d9b 修正共用監控的追蹤器互相誤判、監控事件推進行情時間、15 分 K 跨盤及 60 分 K 完整性。調整夜盤停損冷卻、通知顏色、接近圖標及查詢日期。規則與測試位置見 docs/MAINTENANCE_REFERENCE.md。未改歷史績效。
- 本機編譯與完整回歸 828 項通過。[PR CI](https://github.com/TsunaXX/Stock-app/actions/runs/49502492163) Python 3.12、3.14 各 828 項通過，[合併後 CI](https://github.com/TsunaXX/Stock-app/actions/runs/49503849975) 兩版通過。
- 台北時間 17:15 核對正式站持倉、排隊及待同步均為零。重啟後實測「明天（下個開盤日）」切換 12/16、切回今天，恢復原記錄與 2 秒更新。17:18 原紀錄已還原，新短波計畫由等待轉為模擬持倉，17:20 已核對 Google Sheet 的 n30 結案與同步確認，該筆未新增缺口。19:01 正式站在股票頁，無監控標的，待同步為零。依既有規則，離開指數頁只追蹤持倉。15 分 K 顯示本時段 VWAP，60 分 K 等待完整資料。實際冷卻與通知色彩、長時間穩定性、再斷線仍待持續驗收。

### 2026-12-15 股票當沖 SD2

- 新增分段保護、VWAP 追價與重入驗證、尾盤雙向順勢候選及復盤分類。股票收盤驗證限定正常集合競價銜接。規則及測試位置見 docs/MAINTENANCE_REFERENCE.md。
- 本機 83 項針對性測試通過。首輪本機完整測試 821 項通過，期貨版本對照測試 1 項失敗，d179d4f 補齊對照後單獨重測通過。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49477885138) Python 3.12、3.14 各 822 項通過。[PR #157](https://github.com/TsunaXX/Stock-app/pull/157) 台北時間 2026-12-15 14:24:47 合併至 main 97370da。正式站執行版本與實盤驗收待核對。實際進場機會與績效需追蹤新版本，未重算歷史交易。

### 2026-12-15 股票當沖早盤參考

- 09:00 至 09:15 前，主表及獨立分析等待盤中點位時可顯示完整日 K 參考。既有盤中計畫、進場門檻、提醒及模型流程不變。
- tests/test_stock_setup_patterns.py 共用畫面模擬時間測試、編譯及 CI 指定靜態檢查通過。本機使用獨立暫存目錄通過 811 項。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49437506495) Python 3.12、3.14 各通過 811 項。[PR #156](https://github.com/TsunaXX/Stock-app/pull/156) 於台北時間 2026-12-15 09:29:34 合併至 main 120fe7b。正式站執行版本及早盤實際行情待驗收。

### 2026-12-15 股票盤前保利啟動價

- 股票主表與獨立分析共用 stock_preopen_reference。1R 啟動價達到或越過目標時顯示「保 —」，保留候選原因與原始點位。舊畫面快取重新評估，盤中策略與歷史交易不變。
- tests/test_stock_setup_patterns.py 多空邊界 6 項、編譯和 CI 指定靜態檢查通過。本機全套測試因 pytest 預設暫存目錄拒絕存取而中止，另指定目錄重測前兩項成功。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49434129155) Python 3.12、3.14 各通過 811 項。[PR #155](https://github.com/TsunaXX/Stock-app/pull/155) 於台北時間 2026-12-15 09:06:44 合併至 main 26a18e4。正式站執行版本與盤前畫面待驗收。

### 2026-12-15 指數卡片更新

- 將短波提醒、卡片和交易提醒各自放入固定容器。行情失效提示併入更新時間列，局部更新期間保留正常可讀亮度。維持原訂閱、秒數、模型及策略。
- tests/test_index_card_refresh.py 使用 Streamlit AppTest 驗證正常、等待與恢復時的提示和卡片順序。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49377864051) 在 Python 3.12、3.14 各通過 805 項測試。[PR #154](https://github.com/TsunaXX/Stock-app/pull/154) 於台北時間 2026-12-15 03:59:53 合併至 main 48c0cd8。
- 2026-12-15 本機 Chrome 模擬每 2 秒切換正常與等待狀態。2560 px 寬度下四張卡片未見位移，390 px 寬度下位移從約 42.36 px 降至約 0.09 px。正式站執行版本未核對，實機與長時間使用待驗收。


### 2026-12-15 五版持倉成交時間

- 03:11 台北時間回讀 12 月模型紀錄，已確認夜盤五版實際發布。兩筆計畫中一筆失效、一筆已結案但有缺口，尚無完整驗證平倉。監控逾時把系統時間寫入行情時間，造成其後連號的 42 筆緩衝證據被標為倒序。
- 五版既有持倉將監控事件時間與行情時間分開，保留原缺口及正式績效排除條件。舊交易不修改。本機短波、連續性與缺口測試 39 項通過。[PR #153](https://github.com/TsunaXX/Stock-app/pull/153) 於台北 03:21:51 合併至 be3e2e5，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49370046554) Python 3.12、3.14 各 804 項通過。03:22 雲端回讀五版共三筆，新增一筆監控中斷，仍無完整驗證平倉。待正式站新版本及後續樣本驗收。


### 2026-12-14 夜盤候選發布檢查

- 台北 22:05 正式站已顯示五版說明。觀察到現價已越過停損的候選仍被發布，隨即取消。五版新計畫發布前排除已碰停損或目標的現價，已發布計畫仍按逐筆證據管理。未改日盤、歷史紀錄或同步規則。
- 本機 tests/test_short_wave_night.py 七項通過。[PR #152](https://github.com/TsunaXX/Stock-app/pull/152) 台北時間 22:15:51 合併至 c17c65d。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49304893948) Python 3.12、3.14 各 803 項通過。22:16 正式站顯示五版規則，記錄新交易已開啟，短波今日進場仍為 20，雲端同步中。追蹤程序 SHA 未顯示，待驗證新候選發布邊界與分版平倉結果。

### 2026-12-14 微台夜盤短波五版

- 依 Google Sheet 10–12 月資料，以台北進場時段及完整驗證平倉篩選。短波歷版 26/68 勝，淨 -6,360 元。四版 6/20 勝，淨 -1,630 元，均為空單。欠缺逐筆路徑，無法據此推算五版勝率。
- 新夜盤計畫使用兩筆確認、提早保利及連續失敗冷卻。測試見 tests/test_short_wave_night.py。[PR #151](https://github.com/TsunaXX/Stock-app/pull/151) 於台北時間 2026-12-14 21:57:36 合併至 main a36d5ce。本機 48 項通過，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49301797314) Python 3.12、3.14 各 801 項通過。合併後首次回讀 12 月雲端五版紀錄為 0，正式站執行版本未核對。待後續有效樣本驗收，分版比較勝率、筆數、平均淨損益及回撤。


### 2026-12-14 股票當沖 rr12

- 使用者確認前版已重啟。113c905 加入 3／5 分鐘早盤替代、條件式量能門檻及候選顯示，原始風報比最低 1.2R，淨值保留 1R。新策略版本獨立統計。
- 本機分組 85 項通過。[PR #150](https://github.com/TsunaXX/Stock-app/pull/150) 台北時間 2026-12-14 09:34 合併 f5c0dce。[GitHub CI](https://github.com/TsunaXX/Stock-app/actions/runs/49191672168) Python 3.12、3.14 各 796 項通過。盤中未重啟，執行版本未核對。待正式站與實際行情驗收，未取得今日逐筆重播資料，尚不能推論勝率及進場率。

### 2026-12-13 同步及接近未進場診斷

- 116d8e7 側欄沿用原週期顯示雲端狀態、耗時及異常累計。股期當沖依原模型接收的有序報價觀察未進場樣本，既有「候選與未進場診斷」內按需查詢。未改交易門檻、交易格式或 Google Sheet。
- 本機編譯及阻斷性 Ruff 通過。分組 27 項及修正測試環境後重跑 1 項通過，包含 AppTest、同內容重送、多空觸價、缺口與排除實際進場。[PR #149](https://github.com/TsunaXX/Stock-app/pull/149) 台北時間 2026-12-13 11:35:07 合併 cf28359，[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49061615421) 3.12、3.14 各 792 項通過。六檔合成 58 輪，略過前兩輪後 SQLite 與模型處理中位數停用 5.80 ms、啟用 6.15 ms，交易內容相同。未含網路與畫面。正式站顯示 11:34:25 已回讀驗證，11:35:11 更新程式，尚未顯示新開關。重啟被自動審查阻擋，待確認後驗收程序、窄版及盤中行情。

### 2026-12-13 模型同步與 P1-3

- 使用者回報已重啟前版，先前 5 筆後續狀態未核對。350791d 在本機 SQLite 與模擬雲端重現並處理回應遺失後重送、舊交易衍生欄位差異。沒有刪除待同步資料或改寫歷史績效。
- 股期當沖接近提醒、股票條件缺項及方向縮寫見維護參考。只改顯示及提示，不改進場許可。
- 本機分組 108 項通過，熱更新防護與提示摘要調整後再測 23 項通過（有重疊），編譯及阻斷性 Ruff 通過。[PR #148](https://github.com/TsunaXX/Stock-app/pull/148) 於 2026-12-13 11:07:10 合併至 main b778ae0。[CI](https://github.com/TsunaXX/Stock-app/actions/runs/49059225567) Python 3.12／3.14 各 785 項通過。本機監控復盤另 9 項通過。合併後正式站可切換股期與模型頁，顯示尚未同步。行情佇列 0 批不能證明待同步已清空，未再重啟。實際程序 SHA 未核對，待驗收雲端回讀、待同步趨勢及開盤提醒。

### 2026-12-13 持倉交接與每日復盤

- 本機程式基準 4b4afaf。P0-1 5bf60f9 切頁持倉交接及逐筆 EMA5，P0-2 163a2aa 監控狀態及復原，P0-3 45296ab 寫入回執與重疊持倉隔離，P1-1 7bb855c 每日復盤。分項停用及驗收步驟見[維護參考](docs/MAINTENANCE_REFERENCE.md)。未擴及其他 P1、P2 需求。
- 分批測試 83、61、27 項通過（部分重疊），包含 AppTest、重送、切頁及回退。語法與阻斷性 Ruff 通過。本機合成資料各五輪單次耗時中位數，20 檔監控 0.042 ms、100 筆成交 EMA 0.722 ms、500 筆復盤 30.765 ms。不含網路、儲存、頁面繪製。
- 本機全套收集時 777 項全過，新增回退測試另過。[PR #146 CI](https://github.com/TsunaXX/Stock-app/actions/runs/49029043062) Python 3.12／3.14 各 778 項通過。正式站驗收發現熱更新期間舊追蹤程序無法匯入新版績效函式。bd29505 改用舊模組既有分類相容，若短波模組尚未更新，不採用過期 EMA。新增兩項舊模組測試皆通過。[相容修正 CI](https://github.com/TsunaXX/Stock-app/actions/runs/49031059499) Python 3.12／3.14 各 780 項通過。正式站已確認空資料、夜盤歷史樣本與 390px 窄版復盤。切換日期曾遇 TokenError，重新載入後成功。10:29:38 雲端回讀仍有 5 筆待同步，待清空再重啟驗收新版背景程序。休市未驗證真實逐筆、實機雙裝置及 Google Sheet 實際故障復原。

### 2026-12-12 微台短波鎖定4

- 程式基準 183d36f，範圍僅新發布微台短波 5 分 K。P0 防重複持倉、P1 多週期共振／回測與停損冷卻、弱勢提前出場、P2 分段保護與人工延遲觀察一次更新。沒有平行策略，既有歷史不重算。規格見 [維護參考](docs/MAINTENANCE_REFERENCE.md)。
- 開發時 12 項新版案例及 47 項既有相關案例通過。阻斷性 Ruff 與語法檢查通過。本機回歸啟動時 766 項全過，定稿後另跑新版測試 12 項全過。[PR CI](https://github.com/TsunaXX/Stock-app/actions/runs/48965962339) Python 3.12 及 3.14 各 768 項全過。AppTest 核對接近點位、動能偏弱、重畫去重及 0.7R 提示。
- 合成同向持倉逐筆測試（每輪 1,000 筆，4 輪中位數，僅模型 advance）三版約 205 ms、四版約 268 ms，未包含行情、儲存與網頁。正式站休市，未啟用記錄新交易。
- 待實盤驗收同步後持倉互斥、跨日夜盤冷卻、保價及延遲樣本。未以單夜樣本推定獲利改善。

- 2026-12-12 更新股期戰略室、微台短波及模型追蹤使用說明，統一點位縮寫。已比對 Python 語法樹，變更僅涉及顯示文字。

### 2026-12-11 開發分支：微台持倉與成交證據連續性

- 分支：`codex/index-evidence-continuity`，基底 `12fc60c`（PR #142）。僅開發分支；未合併、未發布或部署。
- 指數計畫以 SQLite 本機提交完成為游標前進條件；忙碌保留原批次並重試，滿載重讀仍可取得的逐筆資料。真缺序與未能驗證的重連仍保留缺口，不以快照／K 棒猜測成交先後，不修刪既有缺口。
- 同一 API 的微台來源可跨手動重繪與計時設定保留；切頁或停止記錄新交易後只續追已有模擬持倉，回復登入後重新綁定並照原規則檢查缺口。工作仍受實際登出與工作階段逾時影響。更新秒數預設及使用者既有設定不變。
- 短波統計分列已進場缺口、未進場缺口、完整待同步及已確認有效。有效績效門檻不變。正式夜盤的缺口率、持倉跨頁持續性與 SQLite 統計待日後另行部署驗收。


- 2026-12-11 指數操作計畫依微台逐筆序號及累計量區分低成交與缺口，持倉缺口後另顯示參考保價。短波最近三筆使用台北時間，縮短進出場通知。正式盤中驗收待實際行情。

- 2026-12-11 股票逆勢延伸突破守價規則於開發分支完成多空測試，策略型態測試 23 項通過。依使用者決定，目前不設單筆預估淨損失金額上限，提前退出回放與第二批影子統計待實作及驗收。

- 2026-12-11 微台短波鎖定3：同向計畫結案或失效後，完整五分 K 收束時間晚於結束時間且候選進場點改變時，可重新發布。盤中逐筆驗收待有效樣本。

- 2026-12-10 P2 補齊模型缺口明細、Excel 數值及 SQLite 鎖定診斷；同步失敗時能取得 SQLite 筆數就顯示剩餘待同步。改版前取鎖曾回報忙碌，成功樣本為清單 16.80 秒，最新月 74 筆／36,809,229 bytes／19.88 秒，model_schema:1。改版後成功讀取清單 12.00 秒、最新月 74 筆／36,809,229 bytes／22.69 秒，model_schema:1。兩次成功樣本不足以判定延遲趨勢。合成與隔離測試驗證三組績效、Excel 數值、同步失敗及鎖定診斷。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48509143559) 各 745 項通過。本次正式驗收使用唯讀回讀及既有熱更新，尚待確認 4 筆待同步是否清空、正式站是否再發生 SQLite 鎖定。

- 2026-12-10 P1 股票盤前預判確認共享入口、保留既有樣本與門檻。修正 1.2% 邊界、缺值處理及觸及率分母；19 項相關測試通過。相同十檔合成樣本新舊版均為有效 2、候選 7、無法建立 1，振幅不足組 1／4／0，其餘 1／3／1。12/03 歷史數字沿用既有紀錄。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48504724415) 各 743 項通過。正式盤後載入已核對，實際試撮與觸價待盤中樣本。

- 2026-12-09 模型雲端回讀實測最新月 72 筆、35,975,658 bytes、19.17 秒；清單回讀 13.50 秒，兩次均成功。忙碌由共用鎖等待逾時回報。Apps Script 合併月份與索引為一次連續範圍寫入及提交，回讀驗證及封存回歸共 17 項通過。[PR #137](https://github.com/TsunaXX/Stock-app/pull/137) 已合併，[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48284807759) 各 729 項通過。12/09 18:56（Asia/Taipei）將既有 Apps Script 部署更新至第 19 版。正式唯讀核對 3 個月分區、最新月 72 筆且無重複 ID，資料量與發布前相同。其中事件約 35.78 MB。發布後單次整月回讀耗時 23.83 秒，實際寫入時間及忙碌頻率仍待觀察。

- 2026-12-09 股票進出場預判欄隱藏「開盤區間替代」標籤，候選、待進場及觀望顯示回歸通過。待機白屏日誌於台北時間 10:39:12 記錄既有工作階段重連，未取得白屏發生當刻的瀏覽器證據，根因待確認。 [Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48273492960) 各 729 項通過。[當天 Keepalive](https://github.com/TsunaXX/Stock-app/actions/runs/48208716517) 09:54:55 進入運行中的 App，未出現休眠喚醒頁。正式驗收在盤後，未觀察到開盤區間候選樣本。

- 2026-12-09 股票當沖新增提前候選與「盤中回測再啟動」，沿用既有串流及風控。合成多空覆蓋提前揭示、回測及未確認等待，逐筆測試涵蓋原突破與回測進場。新版本實際提醒提前秒數、觸發時可執行比例與扣成本績效待累積。 [Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48206121800) 各 729 項通過。相同合成行情測試中，先顯示 104.5 的開盤區間候選，回測確認後以 101.5 重新建立局部突破計畫，舊版在同段行情全程觀望。

- 2026-12-08 [PR #134](https://github.com/TsunaXX/Stock-app/pull/134) 修正股票加回分析清單時，雲端儲存未確認便呼叫尚未定義的同步函式而中止。將既有背景同步相關定義移到股票加回流程之前。隔離測試重現舊版錯誤，確認新版加回、刷新，以及模擬首次雲端寫入失敗後的重試。定向測試 50 項，[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48016000077) 各 728 項通過。正式站主表可載入，未改動實際忽略清單來強制測試雲端寫入失敗。

- 2026-12-08 [PR #133](https://github.com/TsunaXX/Stock-app/pull/133) 指數／選擇權頁分別保存更新間隔。短波 EMA5 與 EMA10 同向時，整數進場最多靠近 0.15 倍五分 K ATR，現有追價、淨風報比及逐筆成交確認繼續生效。新短波計畫使用版本後綴「短波鎖定2」。計畫狀態、帶正負號的即時點差與今日模型統計整合為單列。定向 30 項、整頁回歸、隔離儲存的兩頁重開還原測試通過。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/48009773829) 各 727 項通過。2026-12-08 16:12 正式站已核對單列。雲端設定回讀及盤中實際進場率待驗收。

- 2026-12-08 [PR #132](https://github.com/TsunaXX/Stock-app/pull/132) 股票當沖開盤區間替代與同向量能回升。正式站 09:19 的 7 檔股票中，6 檔受跳空／日 K 型態風報空間阻擋。相同合成多空樣本由 0/2 增至 2/2 具備預判，逐筆測試驗證觸價後模擬進場。定向 22 項、[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47963308017) 各 725 項通過。股票當沖新指紋 ccca2071e1。正式站盤中更新時仍有股票觀望，未觀測到新方案確認進場；須累積盤中樣本核對訊號率及績效。

- 2026-12-05 [PR #131](https://github.com/TsunaXX/Stock-app/pull/131) 股期主表與獨立分析的完整點位統一顯示進／目／停／保，未觸價等狀態與原提示保留。盤前「保 ≈」代表 1R 啟動參考。模型勝率追蹤網頁及 Excel 日期欄統一為年月日，時間欄以台北時間顯示至秒。定向 32 項與 [Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47506860021) 各 722 項通過。正式站熱更新後曾出現模型報表 ImportError，重啟後恢復。已在正式站核對股票主表點位順序、模型歷史明細日期與事件時間；Excel 以測試驗證。

- 2026-12-05 [PR #130](https://github.com/TsunaXX/Stock-app/pull/130) 股票主表與獨立分析共用「股票當沖盤前 v1」。風報比不足但合法的點位列候選；振幅不足另標示。盤前版本、日 K 觸及及盤中對照獨立於正式交易。12/03 上櫃週轉率前十檔重播，有效 2 檔、候選 7 檔、無法建立 1 檔，供比較的舊版有點位 2 檔。定向 39 項通過，[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47471698824) 各 720 項通過。正式站熱更新仍顯示舊點位，重啟後核對永豐登入、股票主表與模型盤前對照。Google Sheet 一度忙碌，稍後成功還原並完成回讀。正式試撮、實盤進場對照與累積績效待驗收。詳見[維護文件](docs/MAINTENANCE_REFERENCE.md#股票當沖盤前-v12026-12-05)。

- 2026-12-04 [PR #129](https://github.com/TsunaXX/Stock-app/pull/129) 股期主表與獨立計算依最後顯示的最長預判或點位配置欄寬。股票下個開盤日處置採橘色預告，依原進場及評分條件判斷；已生效照原規則排除。定向 8 項通過；[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47246803150) 各 716 項通過。桌面與 390px 本機合成行情驗證長文字與表格內橫向捲動。正式版熱更新遇 TokenError，重啟後新版說明可見且模型頁已回讀驗證。正式盤中處置預告個案待驗收。

- 2026-12-04 [PR #128](https://github.com/TsunaXX/Stock-app/pull/128) 補齊 Apps Script 驗證微台短波 V1.2 時漏算的計畫發布時間，保留原始交易 ID 與既有歷史。不同發布時間的計畫均可驗證，異動時間或執行 ID 仍被拒收。功能基準 e51d1e8，main 合併 3d5e6f3。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47152504407) 各 715 項通過。正式 Apps Script Web App 沿用原部署，00:43 更新到第 18 版。正式模型頁先顯示原錯誤，下一輪於 00:44:44（Asia/Taipei）顯示「已回讀驗證」。

- [PR #127](https://github.com/TsunaXX/Stock-app/pull/127) 微台短波 5 分 K 發布後鎖定方向與整數進／停／目；逐筆觸發與模型共用計畫識別。以五分 K ATR 的 0.2 倍、EMA5 及前根結構確認反轉，3／5／10 秒手動許可統計獨立呈現。本機定向回歸 115 項通過；[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47111756117) 各 714 項通過。合成逐筆每筆約 0.159 → 0.203 ms，實際長時間頁面效能待驗收。正式站已拉取合併版；模型頁仍顯示 Google Sheet 忙碌及待同步，待回讀後核對執行版本與盤中逐筆觸發。


- 股票當沖以完整日 K、已訂閱試撮及盤中分 K 調整四種型態。每種型態須通過獨立確認及既有風控；錨點、試撮有效性、版本區隔與模型記錄規則參見維護文件。[PR #126](https://github.com/TsunaXX/Stock-app/pull/126) 已合併；[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/47090325227) 各 708 項通過。主表及獨立分析 AppTest 通過，合成回測樣本 0/3 → 1/3 放行，單檔判斷中位耗時約 0.008 → 0.051 ms。正式盤前試撮、盤中模型成交、兩版本有效預判／進場率及實測效能待前瞻驗收。


- 股市行事曆校驗證交所資料年度，跨年回應改用對應年份的備援。115 年備援與官方日期對照，補標 2/20 春節補假。功能基準 a6942b8；兩項假日回歸通過。正式站待驗收。
- 股票當沖在 09:15 開盤區間完成後，若累積量比低於 1，最近五根完整分鐘量達前兩個可用交易日同時段均量 1.5 倍，可通過量能條件。新訊號保存近5分量比與「近5分放量替代」條件，供版本及績效分析；依條件列已發布訊號數與完整驗證勝率。測試涵蓋缺棒、時段量、門檻及 VWAP 確認；實際新增訊號與勝率待前瞻驗收。

- 2026/12/03 模型勝率報表增加缺口偵測階段、可驗證的中斷前後行情、停損預計與實際淨額差異。歷史事件缺少成交價時留空；新增證據沿用既有成交與事件同步。程式基準 f6f25d3；正式環境新缺口事件待驗收。

- 11/26 股票當沖在開盤區間形成時，逆五日線的新進場須具備至少 1 倍同時段量比。沿用主表、獨立分析與背景模型共用篩選及版本指紋。11 月雲端早盤無缺口已平倉樣本中，量比低於 1 的 5 筆有 4 筆獲利，因此保留順五日線的既有量能門檻。局部策略測試 9 項通過；新版實盤訊號與前瞻績效待驗收。

- [PR #121](https://github.com/TsunaXX/Stock-app/pull/121) 微台日線／15 分 K 的積極模式費波觀察距離由 0.45 擴至 0.60 日 ATR，保持原盤面確認、風險與成本門檻。指數主頁增加區分可進場與模擬進場的去重提醒。指數操作計畫支援 1 秒，5／15 分 K 共用 2 秒快取，沿用負載退避與原串流。選擇權維持最低 2 秒。本機 77 項相關測試通過，合成行情 8 輪間隔 1.06～1.14 秒、策略運算 p95 約 21 ms。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/45586442201) 各 691 項通過。正式站熱更新出現 TokenError，重啟後畫面恢復。17:42 正式頁面核對 1 秒設定、來源時間持續前進，並確認一筆微台日線／15 分 K 模擬空單已進場提醒。原「記錄新交易」開關已恢復開啟，指數頁保留 1 秒供試用。正式站長時間限流與新版策略多日績效待觀察。
- [PR #120](https://github.com/TsunaXX/Stock-app/pull/120) 修復指數／選擇權切回分頁後誤丟緩衝區成交：以已收到的逐筆資料銜接序號，暫停期間不新進場或解除重入條件，已進場部位接續追蹤出場。真正跳號仍保留缺口。微台日線／15 分 K 只在有效 VWAP、策略放行與扣成本風報比至少 1:1 時建立新計畫。11/25 匯出有 9 筆追蹤、4 筆有效交易、3 筆缺口（皆未確認進場）、模擬淨損益 −357 元。可重現切頁造成的缺號機制；匯出缺少原始逐筆，未將全部歷史中斷歸因於切頁或補寫成交。本機定向 40 項、[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/45564300088) 各 688 項通過。正式站重啟前 15:03:24、重啟後 15:11:43 完成雲端回讀並核對原損益，15:11:39 確認微台串流與指數計畫可顯示。正式切頁後觸價記錄與新版策略多交易日績效待驗收。
- [PR #118](https://github.com/TsunaXX/Stock-app/pull/118) 與 [PR #119](https://github.com/TsunaXX/Stock-app/pull/119)：費波與公司分區於首次開啟時背景讀取，暫時逾時自動重試。手動還原觸發新讀取，保護較新的本機設定。費波舊預設值無法阻擋自訂雲端標籤，還原公司時重新綁定追蹤輸入與行事曆勾選。公司「最近同步」統一顯示台北時間。依上次確認清單回復 7 家公司與行事曆勾選，Google Sheet 回讀確認保留 19 筆歷史事件。本機 34 項相關測試通過，[Python 3.12／3.14 完整 CI](https://github.com/TsunaXX/Stock-app/actions/runs/45156466987) 各 685 項通過。正式版重啟後核對費波從 Google Sheet 自動讀回 5 組標籤、公司從 Google Sheet 自動及手動還原後仍保留 7 家勾選，最近同步顯示 2026/11/23 18:27:15。重啟前模型紀錄於 18:35:28 已回讀驗證。
- [PR #117](https://github.com/TsunaXX/Stock-app/pull/117) 股期戰略室股票／期貨當沖前筆停損有缺口時，可在同日以平倉後的新策略許可及連續成交接續原計畫。後續各次保留獨立成交、損益及進場次數；前筆歷史缺口維持參考績效。Google Sheet 驗證支援此執行鏈。定向回歸 65 項、舊版同步相容檢查及 [Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/45105746169) 各 681 項通過。正式站重啟前 11:39:10 及重啟後 11:41:38 均確認當日模型紀錄回讀，11:42 核對新版提示及永豐登入。正式成交觸發與同步新第二次進場待驗收。
- [PR #116](https://github.com/TsunaXX/Stock-app/pull/116) 正式驗收時發現舊元件狀態可能在還原後觸發空清單寫入。改為還原時更新既有元件值，保留使用者主動清空的操作。依 11/18 已驗收設定復原公司清單與行事曆勾選，Google Sheet 回讀保留異常前取得的所有歷史事件，未回溯其他分區。正式站以還原、切到模型頁、切回公司頁驗證清單及勾選持續保留。公司後續背景備份仍可遇到雲端忙碌；頁面合併標示待重試。本機 16 項相關測試與 [Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44725166375) 通過，兩版本各 677 項。模型追蹤 19:18:45 已回讀驗證。
- [PR #115](https://github.com/TsunaXX/Stock-app/pull/115) 股票模型以同日同串流的逐筆與累計成交量核對長間隔，並保留對重連、跳號、行情失效的缺口判定。新缺口保留來源時間、間隔秒數、序號及可取得的量差。11/20 匯出資料顯示停利當下觸發時間間隔判定，缺少原始逐筆量，既有紀錄維持缺口參考。公司資料的還原、備份及背景追蹤狀態合併至還原按鈕旁。本機 104 項相關測試通過。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44722001731) 各 677 項通過。18:56:24 正式站重啟並核對單列狀態。
- [PR #114](https://github.com/TsunaXX/Stock-app/pull/114) 費波與公司 Google Sheet 分區的讀取及忙碌寫入可有限重試，寫入後沿用回讀驗證。公司手動還原接受沒有事件的有效備份，讀取失敗保留本機，備份保留事件歷史與追蹤設定；正式端點唯讀查核曾確認公司資料可讀、費波分區回報服務忙碌。[Python 3.12／3.14 完整 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44259407069) 通過。正式站兩個還原操作均顯示成功。公司備份先顯示待重試，後續端點回讀確認 15:51:31 寫入，包含 7 家行事曆勾選及 15 筆事件；費波 15:51:43 備份回讀含 5 組標籤。費波成功提示後，來源副標仍可能顯示伺服器標籤檔。
- [PR #113](https://github.com/TsunaXX/Stock-app/pull/113) 股票戰略室「市場環境」隨既有主表更新讀取近月臺指期串流，顯示行情來源時間。超過 30 秒或串流中斷時保留前次行情、標示延遲及環境未確認。即時判讀沿用 ±0.3% 門檻。定向回歸、語法及阻斷性 Ruff 檢查通過，[Python 3.12／3.14 完整 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44233437727) 通過。Streamlit 11/18 12:00:20（Asia/Taipei）管理日誌顯示已拉取 main 合併提交 `5847ca81d4655d20c7813e24f8c63d38cf3e79ad`，新工作階段仍顯示舊版。12:07:28 模型頁顯示仍有 2 筆待同步，較早重試曾回報 Google Sheet 忙碌；正式站重啟與新版行情驗收待同步清空。
- [PR #112](https://github.com/TsunaXX/Stock-app/pull/112) 指數操作計畫使用微台日 K、5／15／60 分 K 及實際近月成交；加權作為市場參考。指數短波先按方向、有效報價及成本發布待進場計畫，由微台逐筆成交確認單一點位。更新批次會按成交時間依序驗證進場與出場；日線／15 分 K 顯示模型實際追蹤點位。模擬五秒內進場加停利／停損、下一輪無候選及重播均已通過；Python 語法與倉庫的阻斷性 Ruff 檢查通過。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44098815890) 完整通過。正式站夜盤 TMFK6 串流、5 秒畫面更新、微台短波點位與日線／15 分 K 已核對；60 分 K 當時仍等待完整資料。保留原關閉的記錄新交易設定，正式觸價寫入及回讀待驗收。
- [PR #110](https://github.com/TsunaXX/Stock-app/pull/110) 與 [PR #111](https://github.com/TsunaXX/Stock-app/pull/111)：股票主表自動及手動收盤報價先取永豐；缺項顯示來源提示，依交易日及代號比對交易所，少量上櫃標的優先查櫃買中心個股日成交。已確認進場且尚未出場的股票當沖，依同日正式收盤價結算並保留行情缺口及參考績效分類。[PR #110 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44036620051) 與 [PR #111 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44039414855) 的 Python 3.12／3.14 均通過。15:26 正式站手動更新已核對永豐缺項提示，19:04 後主表顯示 11/17 13:30 正式收盤價核對 6/6；模型頁確認高僑 6234 以 52 元結案並保留缺口參考，19:04:22 顯示已回讀驗證。驗收在盤後完成，交易時段內自動啟動待下一交易日現場核對。
- 11/17 12:47:40（Asia/Taipei）Streamlit 健康檢查出現連線重設，附件未含程序退出原因或資源指標。檢查時正式站可開啟，永豐已登入。程式修復上櫃股票 Yahoo 代號、SEC 拒絕後的來源退避、融資融券輸入初始化與已棄用介面。管理日誌另確認 13:31:07 啟動新程序並重建永豐連線。修復前後皆可開啟正式站。本機 52 項相關測試及信用室 AppTest 通過，[Python 3.12／3.14 完整 CI](https://github.com/TsunaXX/Stock-app/actions/runs/44025487809) 通過。正式站切換融券後出現 90%、0.20%、8‱，外資排行 iframe 內已載入表格。12:47 連線重設根因仍無法從現有記錄判定，SEC 恢復時間與正式站 Yahoo 備援請求待確認。
- [PR #108](https://github.com/TsunaXX/Stock-app/pull/108)：11/16 盤中正式站原視窗股期行情停在 10:08:57，新視窗啟用後也無新行情。快速重新登入回傳 `SessionNotEstablished`，原登出失敗路徑使舊登入快取無法清除。修正先淘汰失效的快取與工作，再取得新永豐連線。股期自動計時期間已有大盤訂閱且盤中逾 120 秒未收到任何行情時，共用連線可退避後自動重建。分鐘 K 暫時失敗按既有間隔重試。行情仍依串流與原交易證據認定。本機 64 項相關回歸測試及 Ruff 通過，[Python 3.12／3.14 完整 CI](https://github.com/TsunaXX/Stock-app/actions/runs/43797360015) 通過。正式站 11:28:18–11:28:34 核對股期兩個視窗同時開啟自動更新，股票本輪 6 檔、期貨本輪 5 檔且各自時間繼續前進；原股票視窗保留已開啟的自動更新。修復分支測試覆蓋登出失敗和自動重連，正式站未刻意中斷永豐連線測試。
- [PR #107](https://github.com/TsunaXX/Stock-app/pull/107)：盤後排名以指定交易日查日 K；非空但落後的來源會繼續查備援，背景優先補落後的股票當沖排名。正式檢查已核實 11/13 的四組法人與融資券來源發布。永豐流量改由共用背景查詢，暫時失敗保留當日最近有效數值和查詢時間。關閉行情自動更新時忽略舊計時狀態，盤後失敗不再要求整頁重跑。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/43665409114) 各 653 項通過。正式站重啟後確認永豐流量持續更新，10:10 顯示 498.61 MB，盤後籌碼資料日為 2026/11/13，10:08:20 的排名快照在後續維護輪次保持穩定，主表自動更新仍為關閉。長時間盤中及手機端尚待核對。
- [PR #105](https://github.com/TsunaXX/Stock-app/pull/105) 分區讀取限時重試，寫入逾時先回讀，模型交易與月份索引都確認後才解除待同步。Apps Script 第 15 版已於 2026-11-12 20:15 部署並成功讀回費波分區。正式模型頁仍回報服務忙碌且保留本機，後續改為月份與索引共用表格掃描、一般請求取鎖最多 3 秒、模型背景最多 10 秒。[PR #106](https://github.com/TsunaXX/Stock-app/pull/106) 已合併並部署 Apps Script 第 16 版；[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/43217233850) 通過。正式費波分區讀取成功，20:31:34 模型頁顯示已回讀驗證、尚有 4 筆待同步。待核對剩餘待同步是否清空及尖峰穩定性。
- [PR #103](https://github.com/TsunaXX/Stock-app/pull/103) 已合併至 main：模型勝率追蹤的完整驗證績效與原始計畫績效以框線卡片分組，重點文字與損益依台股紅利綠損上色；股期交易提醒的模擬淨損益移除無意義的小數 0。GitHub Actions Python 3.12／3.14 與 Ruff 通過（run 43207863007）；正式站部署尚未核對。
- [PR #102](https://github.com/TsunaXX/Stock-app/pull/102) 股票當沖結算日與日 K 分開；以同日永豐整股收盤成交先顯示暫估損益，官方價到齊才結案。價格有差異依官方更正，保留原交易與資料缺口。盤後收盤快照可先保存永豐價，同日官方價優先。
- 股票當沖以近期兩根連續、已完成的 1 分 K 在 VWAP 同向作為額外放行條件；費稅、追價限制與執行鏈證據仍依既有規則。提醒壓縮金額尾數並依損益上色。
- 本機功能提交 `c79c8aa51fb51499106871ecef98fa90e6d3ea7a`：股票主表及獨立分析在自動更新時段保留永豐串流，盤前顯示同日試撮，收盤先顯示收到的整股收盤成交，官方資料可用後比對與更正。試撮與零股不成為模型成交證據。既有策略收盤基準維持原值。定向回歸 4 項與 Ruff、語法檢查通過。
- [PR #100](https://github.com/TsunaXX/Stock-app/pull/100) 股票主表、獨立分析、指數與選擇權切頁後，只保留已確認進場的部位，沿用原成交序列與停損／停利／保利驗證。選擇權仍要求原組合各腿的實際權利金證據。指數與選擇權各有預設關閉的「記錄新交易」開關，行情分析依原方式更新。背景追蹤重用訂閱，平倉或工作階段結束後釋放持倉專用範圍。合成行情驗證股票停利、停損、真實重連缺口、指數及價差單平倉，並確認不補記等待計畫。本機 77 項相關測試通過，契約別名修正後再跑 28 項通過。
- [PR #99](https://github.com/TsunaXX/Stock-app/pull/99) 股票戰略室主表於 13:33 後在既有背景工作核對上市、上櫃當日正式收盤價。先更新已確認股票，缺項保留原報價並顯示等待，補正結果依交易日與代號同步。官方價格僅套用在主表顯示副本，原策略、盤前排名及模型成交證據沿用原資料。自動更新狀態依時段和登入條件即時顯示。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/43006219097) 各 630 項通過。本機 AppTest 確認主表顯示 68.30 時，原策略輸入仍為 66.00。
- [PR #98](https://github.com/TsunaXX/Stock-app/pull/98) 重啟後若首次讀取股票快照逾時，背景回讀成功會還原完整主表。獨立計算與主表分開顯示，成功的股票與期貨獨立結果沿用 Google Sheet 同步。離開交易日或契約到期時不顯示失效策略。模擬啟動逾時、後續恢復、顯式清空及還原獨立分析的本機回歸通過，390px 版面可顯示已還原的股票獨立表格且頁面無橫向溢出。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42944281198) 各 626 項通過，Ruff 與語法檢查通過。正式站重啟前模型紀錄已通過雲端回讀驗證（14:32:54，Asia/Taipei）。
- [PR #97](https://github.com/TsunaXX/Stock-app/pull/97) 股期主表和獨立分析在下一輪結果抵達前保持原行情與點位清晰可讀。股票自動更新期間，缺額遞補在背景處理，成功後維持來源列、遞補列、快速查詢列的排序。Streamlit 1.61.1 模擬連續更新時，1280px 與 390px 兩種寬度都保持表格不變淡。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42938579866) 各 618 項通過。
- [PR #96](https://github.com/TsunaXX/Stock-app/pull/96) 指數短波改顯示與模型共用的整點觸發價；微台模型以有成交量的逐筆成交作為證據。保利狀態分開顯示等待、持倉、出場與行情缺口，60 分 K 納入日線費波撐壓。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42802237222) 各 617 項通過，多空模擬均走完進場、達 1R 啟動、保利出場。Streamlit 18:53:20 拉取合併提交 08b8206220a83e6691eed428294d9d87f5a73754；行情回呼執行版本待驗證。
- [PR #95](https://github.com/TsunaXX/Stock-app/pull/95) 指數操作計畫將保利卡片分別置於短波與日線／15 分 K，頁尾「趨勢與關鍵價位（60 分 K）」新增風險及收益卡片。分鐘 K 優先聚合策略實際需要的資料，休市畫面降頻。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42797236731) 各 615 項通過。68,400 根合成分鐘 K 聚合中位耗時，5／15／60 分 K 分別從 8.12／5.74／39.27 ms 降至 2.24／2.26／6.89 ms。
- PR #95 正式站已核對兩個區塊各自顯示移動保利，60 分 K 顯示四張點數與金額卡片。390px 採兩欄，三組卡片均無橫向溢出。休市降頻與開盤恢復已通過回歸測試；正式站長時間 CPU 與限流狀況待觀察。
- [PR #94](https://github.com/TsunaXX/Stock-app/pull/94) 已成交未平倉的股票當沖以同日交易所正式收盤價補結算，行情缺口列參考績效。正式站已驗收 5 分 K 置頂、底部 60 分 K 產出進場／停損／目標，以及股票收盤結案與缺口標記的雲端回讀。正式紀錄確認指數日線／15 分 K、短波 5 分 K 與選擇權價差單皆有同步；選擇權正式完整進出場仍待驗收。[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42782976664) 各 613 項通過。
- [PR #93](https://github.com/TsunaXX/Stock-app/pull/93) 股期當沖取消進場後重觸，依逐筆成交時間使用當時已發布的候選計畫，保留兩輪更新間的短暫觸價與同批次出場證據。本機相關測試 71 項通過；[Python 3.12／3.14 CI](https://github.com/TsunaXX/Stock-app/actions/runs/42752814383) 完整通過。
- [PR #92](https://github.com/TsunaXX/Stock-app/pull/92) 股票主表與獨立分析的盤外進出場預判改用最新完整日 K，並以收盤價推算下一開盤日的合法漲跌停區間。Python 3.12／3.14 CI 各 603 項通過。正式站確認名單更新時間僅出現在「訊號變化提醒」問號，舊日 K 未顯示盤後點位；取得新日 K 後的點位以回歸測試驗證。
- PR #90 已合併至 main。股票與期貨主表的進出場預判簡化為進／停／目／保；主表自動更新與訊號說明移入問號提示，市場方向文字沿用原字句並依紅漲綠跌呈色。詳細規則與 CI 結果見 [PR #90](https://github.com/TsunaXX/Stock-app/pull/90) 及維護參考。
- PR #90 的 GitHub CI：Python 3.12、3.14 與 Ruff 檢查均通過；正式站已更新，重啟後股票表格及期貨自動更新提示可見。股票主表實際顯示只含進／停／目／保的點位，期貨問號提示內容已核對。
- 開盤參考已驗證可用舊快取追蹤器的資料庫連線讀取，資料庫暫時讀取失敗仍可顯示主表。完整 CI 與正式站核對見對應合併 PR。
- 本次修正股期當沖的觀望價位顯示，新增休市時的近七日開盤參考與 1R 啟動參考價。詳見維護參考 2026-11-09 項目。
- 前次功能為缺口參考績效及成交證據游標修正，詳見 [PR #87](https://github.com/TsunaXX/Stock-app/pull/87)。
- PR #87 記錄本機與 Python 3.12／3.14 CI 各 598 項通過、正式站桌面／手機尺寸及 Excel 驗收；這是既有發布證據，不是此次重跑。
- 既有詳細維護紀錄以 [docs/MAINTENANCE_REFERENCE.md](docs/MAINTENANCE_REFERENCE.md) 為準，不在此重複全部歷史問題。

## 待辦
- 待盤中驗收：符合缺口停損後重入條件的實際成交、進場次數及 Google Sheet 回讀。
- 待正式盤中驗收：以整股連續成交驗證累計量辨識，以及發生缺口時的診斷證據。
- 待正式驗收：實際收盤逐筆成交、官方比對與快照跨裝置讀回。股票當沖新版勝率、交易數與扣成本期望值待多交易日對照，未使用事後行情重算既有交易。
- 待推送、CI 與正式驗收：核對 08:55 起的試撮、13:30 整股收盤串流、延後收盤標的、13:45 停止及官方回讀。本機合成行情已驗證來源優先順序。
- 待正式驗收：盤中開啟指數／選擇權新交易記錄，已進場後切至其他分頁，核對原成交序列、平倉和 Google Sheet 回讀。正式站 CPU 與行情流量待實測。
- 待部署驗收：PR #99 已合併。19:43:54 模型回讀仍有 4 筆待同步，19:47 再查顯示寫入逾時、紀錄保留本機。等雲端回讀完成後重啟，再核對正式收盤價、Google Sheet 回讀及新工作階段顯示。
- 待正式驗收：PR #98 已確認重啟後的主表與獨立計算入口。當時未有已保存的正式獨立結果可供回讀，仍待實際分析成功後以新工作階段核對快照。修正前未保存的獨立分析需重新執行一次。正式行情遞補後的表格順序另待核對。
- 待正式驗收：PR #96 已隨 2026-11-11 14:34 的 Streamlit 重啟部署，重啟前已核對模型雲端回讀。整點進場、保利、15／60 分 K 版面與實際行情回呼仍待核對。
- 待驗收：PR #93 在正式站遇到同批次短暫重觸時的實際記錄。平台熱更新後，盤中模型頁仍有一筆待同步，保留現有連線，未以重啟驗證模型程序版本。
- 待追查：PR #90 與 #95 正式站熱更新後，ModelTracker 初始化的 SQLite BEGIN IMMEDIATE 曾遇到 database is locked。已重啟套用新版，鎖定根因待確認。
- 待驗收：後續交易時段的長時間連續記錄，以及正式站 CPU／記憶體占用；PR #87 未宣稱完成此項。
- 開盤參考：本機指定回歸／AppTest 通過；完整 CI 及正式部署核對見 [PR #88](https://github.com/TsunaXX/Stock-app/pull/88)。下一次實際開盤前的正式行情時段驗收待核對。
- Bridge 替代進度：已建立本倉庫狀態格式與維護規則；仍待本機更新／推送後的手機查詢驗證。不能據此判定整體遷移成功或移除 Bridge。

## 閱讀與更新
一般進度查詢先讀本檔；版本與待辦改變時依 [AGENTS.md](AGENTS.md) 更新。查目前 GitHub HEAD 直接讀分支，不把上方功能基準當成最新文件提交。
