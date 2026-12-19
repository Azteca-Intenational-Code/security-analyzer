import assert from "node:assert/strict";
import http from "node:http";
import net from "node:net";
import { test } from "node:test";
import { isNetworkError, isRetryable, isTlsError, retryDelayMs, TLS12, withNetworkRetry } from "./network_retry.js";
import { preValidateRedirects } from "./prevalidate.js";

// Servidores locales, sin red externa.
const allow = async () => ({ valid: true });
const fast = { delayMs: 5 };

// Responde a cada ClientHello con una alerta TLS fatal de código 0, como el sitio del informe:
// «write EPROTO ...:SSL routines:ssl3_read_bytes:reason(1000)».
function alertServer() {
    const hellos = [];
    const server = net.createServer(sock => sock.once("data", (hello) => {
        hellos.push(hello);
        sock.write(Buffer.from([0x15, 0x03, 0x01, 0x00, 0x02, 0x02, 0x00]));
        setTimeout(() => sock.end(), 100);
    }));
    return { server, hellos };
}

const listen = (server) => new Promise(resolve => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));

test("classifies the TLS cut of the report, resets and timeouts", () => {
    const report = { code: "EPROTO", message: "write EPROTO 0088DD8DBB700000:error:0A0003E8:SSL routines:ssl3_read_bytes:reason(1000)" };
    assert.ok(isTlsError(report) && isRetryable(report) && isNetworkError(report));
    const reset = { code: "ECONNRESET", message: "socket hang up" };
    assert.ok(isRetryable(reset) && !isTlsError(reset));
    const timeout = { message: "Timeout despues de 10000ms" };
    assert.ok(isNetworkError(timeout) && !isRetryable(timeout));
    const refused = { code: "ECONNREFUSED", message: "connect ECONNREFUSED" };
    assert.ok(isNetworkError(refused) && !isRetryable(refused));
    assert.ok(!isNetworkError({ message: "Redireccion a URL no permitida: IP privada" }));
    assert.equal(retryDelayMs({}), 2000);
    assert.equal(retryDelayMs({ SAAF_PREVALIDATE_RETRY_MS: "50000" }), 10000);
    assert.equal(retryDelayMs({ SAAF_PREVALIDATE_RETRY_MS: "x" }), 2000);
});

test("retries a TLS cut once after a pause and then with TLS 1.2", async () => {
    const calls = [];
    const waits = [];
    const res = await withNetworkRetry(async (tls) => {
        calls.push(tls);
        return { error: "write EPROTO ssl3_read_bytes:reason(1000)", code: "EPROTO" };
    }, { delayMs: 7, wait: async (ms) => { waits.push(ms); } });
    assert.deepEqual(calls, [null, null, TLS12]);
    assert.deepEqual(waits, [7]);
    assert.equal(res.tries, 3);
    assert.equal(res.network, true);
});

test("a timeout is not repeated and a recovered request is returned as is", async () => {
    let n = 0;
    const timeout = await withNetworkRetry(async () => { n++; return { error: "Timeout despues de 10ms" }; }, fast);
    assert.equal(n, 1);
    assert.equal(timeout.network, true);
    let m = 0;
    const recovered = await withNetworkRetry(async () => (++m === 1 ? { error: "socket hang up", code: "ECONNRESET" }
        : { status: 200 }), fast);
    assert.equal(recovered.status, 200);
    assert.equal(recovered.tries, 2);
    assert.equal(recovered.network, undefined);
});

test("prevalidation against a server that cuts TLS reports a network failure after three tries", async (t) => {
    const { server, hellos } = alertServer();
    const port = await listen(server);
    t.after(() => server.close());
    const res = await preValidateRedirects(`https://127.0.0.1:${port}/`, { validate: allow, timeoutMs: 2000, retry: fast });
    assert.equal(res.ok, false);
    assert.equal(res.network, true);
    assert.match(res.reason, /^Error en pre-validacion: .*EPROTO/);
    assert.equal(hellos.length, 3);
});

test("prevalidation recovers when the second try answers", async (t) => {
    let connections = 0;
    const server = http.createServer((req, res) => { res.writeHead(200); res.end("ok"); });
    server.on("connection", (sock) => { if (++connections === 1) sock.destroy(); });
    const port = await listen(server);
    t.after(() => server.close());
    const res = await preValidateRedirects(`http://127.0.0.1:${port}/`, { validate: allow, timeoutMs: 2000, retry: fast });
    assert.equal(res.ok, true);
    assert.equal(res.statusCode, 200);
    assert.equal(connections, 2);
});

test("a rejected destination never becomes a network failure", async (t) => {
    const server = http.createServer((req, res) => { res.writeHead(302, { Location: "http://localhost/interno" }); res.end(); });
    const port = await listen(server);
    t.after(() => server.close());
    const validate = async (url) => (new URL(url).hostname === "localhost" ? { valid: false, reason: "interna" } : { valid: true });
    const res = await preValidateRedirects(`http://127.0.0.1:${port}/`, { validate, timeoutMs: 2000, retry: fast });
    assert.equal(res.ok, false);
    assert.equal(res.network, undefined);
    assert.match(res.reason, /no permitida/);
});
