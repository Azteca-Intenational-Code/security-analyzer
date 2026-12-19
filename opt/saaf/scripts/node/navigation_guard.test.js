import assert from "node:assert/strict";
import http from "node:http";
import { test } from "node:test";
import puppeteer from "puppeteer";
import { fallbackEnabled, fallbackError, guardNavigation, networkFallback } from "./navigation_guard.js";

// Servidor local, sin red externa. El validador inyectado acepta 127.0.0.1 y rechaza localhost (el destino
// «interno» de las pruebas anti-SSRF), como en prevalidate.test.js.
const validate = async (url) => (new URL(url).hostname === "localhost"
    ? { valid: false, reason: "IP privada o interna" } : { valid: true });

test("the fallback applies only to network failures and can be switched off", () => {
    const failure = { ok: false, reason: "Error en pre-validacion: write EPROTO", network: true };
    const plan = networkFallback(failure, "https://sitio.example/", {});
    assert.deepEqual(plan, { ok: true, finalUrl: "https://sitio.example/", startUrl: "https://sitio.example/",
        statusCode: null, warning: failure.reason, guarded: true });
    assert.equal(networkFallback({ ok: false, reason: "Redireccion a URL no permitida: x" }, "https://s/", {}), null);
    assert.equal(networkFallback({ ok: true, finalUrl: "https://s/" }, "https://s/", {}), null);
    assert.equal(networkFallback(failure, "https://s/", { SAAF_SCRAPER_TLS_FALLBACK: "0" }), null);
    assert.equal(fallbackEnabled({}), true);
    assert.equal(fallbackError("net::ERR_BLOCKED_BY_CLIENT", [{ url: "x", reason: "IP privada" }], plan),
        "Redireccion a URL no permitida: IP privada");
    assert.equal(fallbackError("net::ERR_SSL_PROTOCOL_ERROR", [], plan),
        "net::ERR_SSL_PROTOCOL_ERROR (pre-validación: Error en pre-validacion: write EPROTO)");
    assert.equal(fallbackError("boom", null, { ok: true }), "boom");
});

test("Chromium with the guard follows allowed redirects and blocks internal destinations", async (t) => {
    let base;
    const server = http.createServer((req, res) => {
        const go = (location) => { res.writeHead(302, { Location: location }); res.end(); };
        const html = (body) => { res.writeHead(200, { "Content-Type": "text/html" }); res.end(body); };
        if (req.url === "/start") return go("/ok");
        if (req.url === "/ok") return html("<main><p>ok</p><img src='/img.png'></main>");
        if (req.url === "/img.png") { res.writeHead(200, { "Content-Type": "image/png" }); return res.end(); }
        if (req.url === "/internal") return go(base.replace("127.0.0.1", "localhost") + "/ok");
        if (req.url === "/js") return html(`<p>x</p><script>location.href = ${JSON.stringify(base.replace("127.0.0.1", "localhost") + "/ok")}</script>`);
        res.writeHead(404); res.end();
    });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    base = `http://127.0.0.1:${server.address().port}`;
    const browser = await puppeteer.launch({ headless: true });
    t.after(async () => { await browser.close(); server.close(); });

    // Redirección permitida: se sigue y los recursos de la página cargan.
    let page = await browser.newPage();
    let blocked = await guardNavigation(page, validate);
    const response = await page.goto(`${base}/start`, { waitUntil: "load" });
    assert.equal(response.status(), 200);
    assert.equal(page.url(), `${base}/ok`);
    assert.deepEqual(blocked, []);
    await page.close();

    // Redirección a un destino interno: Chromium no la sigue.
    page = await browser.newPage();
    blocked = await guardNavigation(page, validate);
    await assert.rejects(page.goto(`${base}/internal`, { waitUntil: "load" }), /ERR_BLOCKED_BY_CLIENT|ERR_FAILED/);
    assert.equal(blocked.length, 1);
    assert.match(blocked[0].url, /^http:\/\/localhost:/);
    assert.equal(blocked[0].reason, "IP privada o interna");
    await page.close();

    // Navegación por JS a un destino interno: Chromium no llega a él (muestra su página de error) y queda
    // registrada, para que scraper.js no analice esa página como si fuera el sitio.
    page = await browser.newPage();
    blocked = await guardNavigation(page, validate);
    await page.goto(`${base}/js`, { waitUntil: "load" });
    await new Promise(resolve => setTimeout(resolve, 500));
    assert.doesNotMatch(page.url(), /localhost/);
    assert.equal(blocked.length, 1);
    assert.match(blocked[0].url, /^http:\/\/localhost:/);
    await page.close();
});
