import assert from "node:assert/strict";
import http from "node:http";
import { test } from "node:test";
import puppeteer from "puppeteer";
import { trackHttpDocument } from "./http_document.js";

// Servidor local, sin red externa. Mismo orden que scraper.js: goto con domcontentloaded y espera de 3 s.
const ROUTES = {
    "/redir": (res) => { res.writeHead(301, {Location: "/target"}); res.end(); },
    "/target": (res) => page(res, "<p>destino</p>"),
    "/js-early": (res) => page(res, "<script>location.replace('/target')</script>"),
    "/js-late": (res) => page(res, "<p>hola</p><script>setTimeout(() => location.href = '/target', 500)</script>"),
    "/meta": (res) => page(res, '<meta http-equiv="refresh" content="1;url=/target"><p>meta</p>'),
    "/redir-js": (res) => { res.writeHead(302, {Location: "/js-late"}); res.end(); },
    "/early-dead": (res) => page(res, "<script>location.replace('/dead')</script>"),
    "/dead": (res) => page(res, "<p>no existe</p>", 404),
    "/gone-js": (res) => page(res, "<script>setTimeout(() => location.href = '/target', 500)</script>", 404),
};

function page(res, body, status = 200) {
    res.writeHead(status, {"Content-Type": "text/html"});
    res.end(`<!doctype html><html><body>${body}</body></html>`);
}

test("http_url is the served document, before any JS or meta refresh navigation", async (t) => {
    const server = http.createServer((req, res) => (ROUTES[req.url] || ((r) => page(r, "404")))(res));
    await new Promise((ok) => server.listen(0, "127.0.0.1", ok));
    t.after(() => server.close());
    const base = `http://127.0.0.1:${server.address().port}`;
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());

    const expected = {
        // [documento servido (http_url), su estado HTTP, documento final (page.url())]
        "/redir": ["/target", 200, "/target"],            // 301: el contenido es del destino
        "/target": ["/target", 200, "/target"],
        "/js-early": ["/js-early", 200, "/target"],        // goto devuelve la respuesta de /target
        "/js-late": ["/js-late", 200, "/target"],
        "/meta": ["/meta", 200, "/target"],
        "/redir-js": ["/js-late", 200, "/target"],         // 302 y después JS
        "/early-dead": ["/early-dead", 200, "/dead"],      // goto da 404, el del destino
        "/gone-js": ["/gone-js", 404, "/target"],
    };
    for (const [path, [served, status, final]] of Object.entries(expected)) {
        const tab = await browser.newPage();
        const httpDocument = trackHttpDocument(tab);
        // Plazo amplio: con la máquina cargada, Chrome puede tardar más de 20 s en una navegación local.
        await tab.goto(base + path, {waitUntil: "domcontentloaded", timeout: 60000});
        await new Promise((ok) => setTimeout(ok, 3000));
        assert.deepEqual(httpDocument(), {url: base + served, status}, path);
        assert.equal(tab.url(), base + final, path);
        await tab.close();
    }
});
