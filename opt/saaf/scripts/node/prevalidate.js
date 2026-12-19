// Prevalidación anti-SSRF de las redirecciones HTTP, antes de abrir Chromium (scraper.js).
//
// Sigue 301, 302, 303, 307 y 308 con GET y valida cada destino con `validate` (en scraper.js,
// validateUrlWithDns) antes de pedirlo. Desde el primer 307/308, guarda las cookies que fija cada respuesta y
// las envía en los saltos siguientes, como Chromium: una puerta que fija una cookie y redirige, a la misma URL
// o a otra con un contador o un token, llega así a la página. Antes de ese salto no envía cookies, igual que
// Chromium, que empieza sin ellas en finalUrl: los dos recorren la misma cadena.
//
// Devuelve {ok: true, finalUrl, startUrl, statusCode, warning?} o {ok: false, reason}:
// - finalUrl: la URL tras las redirecciones (prevalidated_url del resultado del scraper).
// - startUrl: donde empieza Chromium, ya validada. Es la primera URL que respondió 307/308, como antes de
//   seguir esos saltos: desde ahí Chromium recibe las mismas cookies que la prevalidación. Sin 307/308, finalUrl.
// Tras un 307/308, un fallo posterior que no sea un destino rechazado por `validate` (bucle, demasiados saltos,
// red, timeout, Location ausente o inválido) no impide la captura, como antes de seguirlos: devuelve ok con
// finalUrl en la última URL validada, warning con el motivo, y Chromium sigue desde startUrl. Con warning,
// finalUrl no es el destino del servidor: scraper.js no lo informa como prevalidated_url.
// Un fallo de red o TLS (corte de la negociación, reset) se repite antes de darlo por bueno (network_retry.js).
// Si aun así falla, {ok: false, reason, network: true}: scraper.js puede probar con Chromium validando cada
// navegación (navigation_guard.js).
import http from "http";
import https from "https";
import { URL } from "url";
import { withNetworkRetry } from "./network_retry.js";

const REDIRECTS = [301, 302, 303, 307, 308];

function domainMatches(host, cookie) {
    return host === cookie.domain || (!cookie.hostOnly && host.endsWith("." + cookie.domain));
}

// Cabecera Cookie para `url` con las cookies del tarro que le corresponden (dominio, ruta y Secure).
export function cookieHeader(jar, url) {
    const u = new URL(url);
    const host = u.hostname.toLowerCase();
    const path = u.pathname || "/";
    return jar
        .filter(c => domainMatches(host, c)
            && (path === c.path || path.startsWith(c.path.endsWith("/") ? c.path : c.path + "/"))
            && (!c.secure || u.protocol === "https:"))
        .map(c => `${c.name}=${c.value}`)
        .join("; ");
}

// Guarda en el tarro las cookies de las cabeceras Set-Cookie de la respuesta a `url`. Un Domain que no
// corresponde al host se ignora; Max-Age <= 0 o un Expires pasado borran la cookie.
export function storeCookies(jar, url, setCookie) {
    const host = new URL(url).hostname.toLowerCase();
    for (const line of [].concat(setCookie || [])) {
        const [pair, ...attrs] = String(line).split(";");
        const eq = pair.indexOf("=");
        if (eq <= 0) continue;
        const name = pair.slice(0, eq).trim();
        const value = pair.slice(eq + 1).trim();
        let domain = host, hostOnly = true, path = "/", secure = false, expired = false, foreign = false;
        for (const attr of attrs) {
            const i = attr.indexOf("=");
            const key = (i < 0 ? attr : attr.slice(0, i)).trim().toLowerCase();
            const val = i < 0 ? "" : attr.slice(i + 1).trim();
            if (key === "domain" && val) {
                const d = val.replace(/^\./, "").toLowerCase();
                if (host === d || host.endsWith("." + d)) {
                    domain = d;
                    hostOnly = false;
                } else {
                    foreign = true;
                }
            } else if (key === "path" && val.startsWith("/")) {
                path = val;
            } else if (key === "secure") {
                secure = true;
            } else if (key === "max-age" && val !== "" && Number(val) <= 0) {
                expired = true;
            } else if (key === "expires" && Date.parse(val) <= Date.now()) {
                expired = true;
            }
        }
        if (foreign) continue;
        const old = jar.findIndex(c => c.name === name && c.domain === domain && c.path === path);
        if (old >= 0) jar.splice(old, 1);
        if (!expired) jar.push({ name, value, domain, hostOnly, path, secure });
    }
}

function request(url, cookie, timeoutMs, userAgent, tls = null) {
    return new Promise((resolve) => {
        const client = new URL(url).protocol === "https:" ? https : http;
        const headers = { "User-Agent": userAgent };
        if (cookie) headers.Cookie = cookie;
        const req = client.get(url, {
            // SECURITY: rejectUnauthorized:false permite redirecciones HTTPS con certificados autofirmados o
            // caducados. Riesgo MITM si un atacante controla un hop intermedio. Mitigación: solo se usa en la
            // prevalidación de redirecciones, no en la navegación de Chromium.
            rejectUnauthorized: false,
            timeout: timeoutMs,
            headers,
            // Solo en el reintento tras un fallo de TLS (network_retry.TLS12); si no, los valores de Node.
            ...(tls || {}),
        }, (res) => {
            resolve({ status: res.statusCode, location: res.headers.location, setCookie: res.headers["set-cookie"] });
            req.destroy();
        });
        req.on("error", (err) => resolve({ error: err.message, code: err.code }));
        req.on("timeout", () => req.destroy(new Error(`Timeout despues de ${timeoutMs}ms`)));
    });
}

export async function preValidateRedirects(startUrl, {
    maxRedirects = 5,
    timeoutMs = 10000,
    validate,
    userAgent = "SAAF-PreValidate/6.7.14",
    retry = {},  // opciones de withNetworkRetry (las pruebas acortan la pausa)
} = {}) {
    let currentUrl = startUrl;
    let redirectCount = 0;
    let startAt = null;  // primer 307/308: Chromium empieza aquí; activa las cookies y la tolerancia a fallos
    const visited = new Set();
    const jar = [];
    const fail = (reason) => startAt
        ? { ok: true, finalUrl: currentUrl, startUrl: startAt, statusCode: null, warning: reason }
        : { ok: false, reason };

    for (;;) {
        const cookie = cookieHeader(jar, currentUrl);
        // La misma URL con otras cookies no es un bucle (la puerta que fija una cookie y redirige a sí misma).
        const key = `${currentUrl}\n${cookie}`;
        if (visited.has(key)) return fail("Redireccion circular detectada");
        visited.add(key);

        const res = await withNetworkRetry((tls) => request(currentUrl, cookie, timeoutMs, userAgent, tls), retry);
        if (res.error) {
            const failure = fail(`Error en pre-validacion: ${res.error}`);
            return !failure.ok && res.network ? { ...failure, network: true } : failure;
        }
        if ((res.status === 307 || res.status === 308) && !startAt) {
            // Chromium empieza aquí sin cookies: las visitas anteriores, sin tarro, no son las suyas. El
            // contador de saltos sigue desde rawUrl, para no alargar la prevalidación.
            startAt = currentUrl;
            visited.clear();
            visited.add(key);
        }
        if (startAt) storeCookies(jar, currentUrl, res.setCookie);
        if (!REDIRECTS.includes(res.status)) {
            return { ok: true, finalUrl: currentUrl, startUrl: startAt || currentUrl, statusCode: res.status };
        }
        if (!res.location) return fail(`Redireccion ${res.status} sin cabecera Location`);
        let nextUrl;
        try {
            nextUrl = new URL(res.location, currentUrl).href;
        } catch (e) {
            return fail(`Location invalido: ${res.location}`);
        }
        // Un destino rechazado (anti-SSRF) o que no se puede validar detiene siempre la captura.
        let check;
        try {
            check = await validate(nextUrl);
        } catch (err) {
            return { ok: false, reason: `Error validando redireccion: ${err.message}` };
        }
        if (!check || !check.valid) {
            return { ok: false, reason: `Redireccion a URL no permitida: ${check ? check.reason : "sin motivo"}` };
        }
        if (redirectCount >= maxRedirects) return fail(`Demasiadas redirecciones (max ${maxRedirects})`);
        currentUrl = nextUrl;
        redirectCount++;
    }
}
