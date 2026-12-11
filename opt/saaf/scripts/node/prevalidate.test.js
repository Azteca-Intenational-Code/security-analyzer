import assert from "node:assert/strict";
import http from "node:http";
import { test } from "node:test";
import { cookieHeader, preValidateRedirects, storeCookies } from "./prevalidate.js";

// Servidor local, sin red externa. El validador inyectado acepta 127.0.0.1 y rechaza localhost (el destino
// «interno» de las pruebas anti-SSRF).
function cookies(req) {
    return Object.fromEntries((req.headers.cookie || "").split(/;\s*/).filter(Boolean).map(c => c.split("=")));
}

function routes(base) {
    const go = (res, status, location, extra = {}) => { res.writeHead(status, { Location: location, ...extra }); res.end(); };
    const ok = (res) => { res.writeHead(200, { "Content-Type": "text/html" }); res.end("<p>ok</p>"); };
    let attempt = 0;
    return {
        "/a": (req, res) => go(res, 301, "/b"),
        "/b": (req, res) => go(res, 302, "/end"),
        "/end": (req, res) => ok(res),
        // Puerta de cookie con 307 hacia una URL que cambia en cada intento
        "/gate": (req, res) => cookies(req).g ? ok(res) : go(res, 307, `/gate?attempt=${++attempt}`, { "Set-Cookie": "g=1; Path=/" }),
        // Puerta de cookie con 307 hacia sí misma
        "/fixed": (req, res) => cookies(req).f ? ok(res) : go(res, 307, "/fixed", { "Set-Cookie": "f=1" }),
        "/via302": (req, res) => go(res, 302, "/t307"),
        "/t307": (req, res) => go(res, 307, "/end"),
        "/loop1": (req, res) => go(res, 302, "/loop2"),
        "/loop2": (req, res) => go(res, 302, "/loop1"),
        "/m0": (req, res) => go(res, 301, "/m1"),
        "/m1": (req, res) => go(res, 301, "/m2"),
        "/m2": (req, res) => go(res, 301, "/m3"),
        "/m3": (req, res) => go(res, 301, "/m4"),
        "/m4": (req, res) => go(res, 301, "/m5"),
        "/m5": (req, res) => go(res, 301, "/m6"),
        "/m6": (req, res) => go(res, 301, "/end"),
        "/long": (req, res) => go(res, 307, "/m1"),
        "/to-internal": (req, res) => go(res, 308, `${base.replace("127.0.0.1", "localhost")}/end`),
        // Con la cookie, la puerta lleva a un destino interno: también se valida
        "/cookie-internal": (req, res) => cookies(req).c
            ? go(res, 302, `${base.replace("127.0.0.1", "localhost")}/end`)
            : go(res, 307, "/cookie-internal", { "Set-Cookie": "c=1" }),
        // Tras el 307, la cadena vuelve a un 302 anterior que ahora fija la cookie: no es un bucle
        "/q302": (req, res) => go(res, 302, "/u307", { "Set-Cookie": "q=1" }),
        "/u307": (req, res) => go(res, 307, "/needs-int"),
        "/needs-int": (req, res) => cookies(req).q
            ? go(res, 302, `${base.replace("127.0.0.1", "localhost")}/interno`) : go(res, 302, "/q302"),
        "/to-slow": (req, res) => go(res, 307, "/slow"),
        "/slow": () => {},
        "/no-location": (req, res) => { res.writeHead(307, { "Set-Cookie": "n=1" }); res.end(); },
        // Antes de un 307/308 no se envían cookies, igual que Chromium, que empieza sin ellas en finalUrl
        "/s1": (req, res) => go(res, 302, "/x1", { "Set-Cookie": "k=1" }),
        "/x1": (req, res) => cookies(req).k ? ok(res) : go(res, 302, `${base.replace("127.0.0.1", "localhost")}/x1`),
        "/s2": (req, res) => go(res, 302, "/x2", { "Set-Cookie": "z=1" }),
        "/x2": (req, res) => cookies(req).z ? go(res, 302, `${base.replace("127.0.0.1", "localhost")}/x2`) : ok(res),
    };
}

test("prevalidation follows the server redirects and starts Chromium at the first 307/308", async (t) => {
    let table;
    const server = http.createServer((req, res) => (table[req.url.split("?")[0]] || ((q, r) => { r.writeHead(404); r.end(); }))(req, res));
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    t.after(() => { server.closeAllConnections(); server.close(); });
    const base = `http://127.0.0.1:${server.address().port}`;
    table = routes(base);
    const validate = async (url) => new URL(url).hostname === "127.0.0.1"
        ? { valid: true } : { valid: false, reason: "host interno" };
    const run = (path, opts = {}) => preValidateRedirects(base + path, { validate, timeoutMs: 2000, ...opts });

    let r = await run("/a");
    assert.deepEqual([r.ok, r.finalUrl, r.startUrl, r.statusCode], [true, base + "/end", base + "/end", 200]);

    // La puerta de cookie llega a la página con la cookie; Chromium empieza en el 307 para recibirla
    r = await run("/gate");
    assert.deepEqual([r.ok, r.finalUrl, r.startUrl, r.statusCode], [true, base + "/gate?attempt=1", base + "/gate", 200]);
    r = await run("/fixed");
    assert.deepEqual([r.ok, r.finalUrl, r.startUrl, r.statusCode], [true, base + "/fixed", base + "/fixed", 200]);
    r = await run("/via302");
    assert.deepEqual([r.ok, r.finalUrl, r.startUrl], [true, base + "/end", base + "/t307"]);
    // Sin 307/308, la prevalidación ve lo mismo que Chromium en finalUrl, sin cookies
    r = await run("/s1");
    assert.deepEqual([r.ok, r.reason], [false, "Redireccion a URL no permitida: host interno"]);
    r = await run("/s2");
    assert.deepEqual([r.ok, r.finalUrl, r.startUrl], [true, base + "/x2", base + "/x2"]);

    // Sin 307/308, un bucle o demasiados saltos detienen la captura
    r = await run("/loop1");
    assert.deepEqual([r.ok, r.reason], [false, "Redireccion circular detectada"]);
    r = await run("/m0");
    assert.deepEqual([r.ok, r.reason], [false, "Demasiadas redirecciones (max 5)"]);

    // Tras un 307/308, un fallo que no es un destino bloqueado no la detiene: Chromium sigue desde el 307
    r = await run("/long");
    assert.deepEqual([r.ok, r.startUrl, r.finalUrl, r.warning], [true, base + "/long", base + "/m5", "Demasiadas redirecciones (max 5)"]);
    r = await run("/to-slow", { timeoutMs: 1500 });  // holgado para el primer salto con la máquina cargada
    assert.deepEqual([r.ok, r.startUrl, r.finalUrl], [true, base + "/to-slow", base + "/slow"]);
    assert.match(r.warning, /Timeout/);
    r = await run("/no-location");
    assert.deepEqual([r.ok, r.startUrl, r.warning], [true, base + "/no-location", "Redireccion 307 sin cabecera Location"]);

    // Un destino interno se rechaza siempre, también tras un 307/308 o detrás de la cookie
    r = await run("/to-internal");
    assert.deepEqual([r.ok, r.reason], [false, "Redireccion a URL no permitida: host interno"]);
    r = await run("/cookie-internal");
    assert.deepEqual([r.ok, r.reason], [false, "Redireccion a URL no permitida: host interno"]);
    r = await run("/q302");
    assert.deepEqual([r.ok, r.reason], [false, "Redireccion a URL no permitida: host interno"]);
});

test("the cookie jar follows Domain, Path, Secure and expiry", () => {
    const jar = [];
    storeCookies(jar, "https://www.example.test/a/", [
        "s=1; Domain=.example.test; Path=/",
        "p=2; Path=/a",
        "sec=3; Secure",
        "foreign=4; Domain=other.test",
    ]);
    assert.equal(cookieHeader(jar, "https://shop.example.test/x"), "s=1");
    assert.equal(cookieHeader(jar, "https://www.example.test/a/b"), "s=1; p=2; sec=3");
    assert.equal(cookieHeader(jar, "http://www.example.test/ab"), "s=1");
    assert.equal(cookieHeader(jar, "https://other.test/"), "");
    storeCookies(jar, "https://www.example.test/", ["s=; Domain=example.test; Max-Age=0"]);
    assert.equal(cookieHeader(jar, "https://shop.example.test/x"), "");
});
