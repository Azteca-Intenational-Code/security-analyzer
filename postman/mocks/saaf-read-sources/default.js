const http = require("node:http");

const site = "https://campaign.example.test";

function answer(res, status, body, headers = {}) {
    res.writeHead(status, { "Content-Type": "application/json", ...headers });
    res.end(JSON.stringify(body));
}

http.createServer((req, res) => {
    const { pathname, searchParams } = new URL(req.url, "http://localhost");
    if (req.method === "GET" && pathname === "/wp-json/wp/v2/posts") {
        const page = Number(searchParams.get("page"));
        if (![1, 2].includes(page) || searchParams.get("status") !== "publish"
                || !searchParams.has("modified_after") || searchParams.get("orderby") !== "modified") {
            return answer(res, 400, { code: "rest_invalid_param" });
        }
        return answer(res, 200, [{
            id: page, link: site + "/fixture-" + page + "/", modified_gmt: "2026-12-04T15:00:00",
        }], { "X-WP-TotalPages": "2" });
    }
    if (req.method === "GET" && pathname === "/wp-json/wp/v2/pages") {
        return answer(res, 503, { code: "temporarily_unavailable" });
    }
    if (req.method === "POST" && pathname === "/v1/urlInspection/index:inspect") {
        const body = req.body || {};
        if (body.siteUrl !== "sc-domain:campaign.example.test" || typeof body.inspectionUrl !== "string") {
            return answer(res, 400, { error: { status: "INVALID_ARGUMENT" } });
        }
        if (body.inspectionUrl.endsWith("/denied")) {
            return answer(res, 403, { error: { status: "PERMISSION_DENIED" } });
        }
        return answer(res, 200, { inspectionResult: { indexStatusResult: {
            verdict: "NEUTRAL", coverageState: "URL is unknown to Google",
        } } });
    }
    if (req.method === "GET" && pathname === "/search.json") {
        if (searchParams.get("engine") !== "google" || !searchParams.get("q")?.startsWith("site:campaign.example.test")) {
            return answer(res, 400, { error: "Invalid query" });
        }
        return answer(res, 200, { search_information: { organic_results_state: "Fully empty" } });
    }
    return answer(res, 501, { error: "Fixture not implemented for this route" });
}).listen(process.env.PORT);
