export default {
  async fetch(request, env, ctx) {
    // 僅允許 GET 請求
    if (request.method !== "GET") {
      return new Response("Method Not Allowed", { status: 405 });
    }

    const url = new URL(request.url);
    const targetUrl = `https://openapi.taifex.com.tw${url.pathname}${url.search}`;
    const CACHE_TTL = 60;

    // 1. 嘗試讀取快取
    const cache = caches.default;
    const cacheKey = new Request(targetUrl, request);
    let response = await cache.match(cacheKey);

    if (response) {
      const hitHeaders = new Headers(response.headers);
      hitHeaders.set("X-Cache", "HIT");
      return new Response(response.body, {
        status: response.status,
        headers: hitHeaders,
      });
    }

    // 2. 未命中快取，向期交所抓取資料
    const upstreamResponse = await fetch(targetUrl, {
      headers: {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
      },
      cf: {
        cacheTtl: CACHE_TTL,
        cacheEverything: true,
      },
    });

    const responseHeaders = new Headers(upstreamResponse.headers);
    responseHeaders.set("X-Cache", "MISS");

    response = new Response(upstreamResponse.body, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });

    // 僅快取成功的回應
    if (upstreamResponse.ok) {
      responseHeaders.set("Cache-Control", `public, max-age=${CACHE_TTL}`);
      response = new Response(response.body, {
        status: response.status,
        headers: responseHeaders,
      });
      ctx.waitUntil(cache.put(cacheKey, response.clone()));
    }

    return response;
  },
};
