# TAIFEX OpenAPI Proxy (Google Cloud Run - `asia-east1`)

極簡轉發代理，部署於 Google Cloud Run 台灣彰化機房（`asia-east1`），解決海外節點（如 Streamlit Community Cloud、Cloudflare Worker 海外 PoP）呼叫 `openapi.taifex.com.tw` 遭期交所 WAF 回傳 HTTP 403 的問題。

## 允許端點（僅支援 `GET`）
- `GET /healthz` → `200 {"status": "ok"}`
- `GET /v1/DailyMarketReportFut`
- `GET /v1/SingleStockFuturesMargining`
- `GET /v1/SingleStockFuturesETFMargining`
- `GET /v1/IndexFuturesAndOptionsMargining`

其餘 HTTP 方法回傳 `405 Method Not Allowed`，非白名單路徑回傳 `404 Not Found`。

## 抓取與快取策略
1. 先以 `requests` 抓取（精簡 `Accept` / `Accept-Language` / 瀏覽器 `User-Agent` / `Referer: https://openapi.taifex.com.tw/`，`timeout=(5, 15)`）。
2. 若回傳非 200（如 403）或發生例外，自動 fallback 至 `curl_cffi`（`impersonate='chrome'`，僅帶精簡 `Accept` / `Accept-Language`，不覆寫 `User-Agent`）。
3. 驗證回傳為非空 JSON list 後才回傳 `application/json`，並於記憶體快取 **60 秒**（僅快取 200 有效回應，不快取錯誤；回應標頭附 `X-Cache: HIT` 或 `MISS`）。

## 部署指令

```bash
cd cloud-run/taifex-proxy
gcloud run deploy taifex-proxy \
  --source . \
  --region=asia-east1 \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --memory=256Mi \
  --cpu=1 \
  --timeout=30
```

> 若使用多專案環境，請加上 `--project=<YOUR_GCP_PROJECT_ID>`。

## 部署後驗證

```bash
PROXY_URL="https://<YOUR_CLOUD_RUN_URL>"
curl -i "$PROXY_URL/healthz"
for ep in DailyMarketReportFut SingleStockFuturesMargining SingleStockFuturesETFMargining IndexFuturesAndOptionsMargining; do
  echo "=== $ep ==="
  curl -sS -o /dev/null -D - "$PROXY_URL/v1/$ep" | grep -iE "^(HTTP/|x-cache:|content-type:)"
done
```

## Streamlit Cloud Secrets 設定
將部署取得的 Cloud Run 網址填入 Streamlit Cloud 後台 Secrets（切勿提交至 Git）：

```toml
taifex_openapi_proxy_url = "https://<YOUR_CLOUD_RUN_URL>"
```
