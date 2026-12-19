// Respaldo de scraper.js cuando la prevalidación (prevalidate.js) no obtiene respuesta por un fallo de red o TLS.
//
// Algunos sitios (o el cortafuegos que tienen delante) cortan la negociación TLS del cliente HTTP de Node y sí
// aceptan la de Chromium. Antes, ese fallo terminaba la captura sin abrir Chromium. Ahora Chromium lo intenta
// desde la URL pedida, pero con la interceptación de peticiones activa: cada navegación del marco principal,
// también cada redirección y las navegaciones por JS o meta refresh, se valida con la misma función anti-SSRF
// (validateUrlWithDns) antes de hacerse, y se aborta si no está permitida. Así se conserva la protección que
// daba la prevalidación.
//
// SAAF_SCRAPER_TLS_FALLBACK=0 vuelve al comportamiento anterior (sin respaldo) sin desplegar.

export function fallbackEnabled(env = process.env) {
    return String(env.SAAF_SCRAPER_TLS_FALLBACK ?? "1").trim() !== "0";
}

// Resultado de prevalidación con el que scraper.js abre Chromium protegido, o null si no corresponde: la
// prevalidación funcionó, falló por otro motivo (un destino rechazado nunca usa el respaldo) o está apagado.
export function networkFallback(preCheck, rawUrl, env = process.env) {
    if (!preCheck || preCheck.ok || !preCheck.network || !fallbackEnabled(env)) return null;
    return { ok: true, finalUrl: rawUrl, startUrl: rawUrl, statusCode: null, warning: preCheck.reason, guarded: true };
}

function isMainFrameNavigation(page, req) {
    try {
        return req.isNavigationRequest() && req.frame() === page.mainFrame();
    } catch (e) {
        return false;
    }
}

// Activa la interceptación en `page` y valida cada navegación del marco principal con validate(url), que
// devuelve {valid, reason}. Las demás peticiones (recursos, marcos internos) siguen igual que sin respaldo.
// Devuelve la lista de navegaciones bloqueadas [{url, reason}], que se llena mientras la página carga.
export async function guardNavigation(page, validate) {
    const blocked = [];
    await page.setRequestInterception(true);
    page.on("request", async (req) => {
        if (typeof req.isInterceptResolutionHandled === "function" && req.isInterceptResolutionHandled()) return;
        let reason = null;
        if (isMainFrameNavigation(page, req)) {
            const url = req.url();
            if (url !== "about:blank") {
                if (!/^https?:\/\//i.test(url)) {
                    reason = "esquema no permitido";
                } else {
                    try {
                        const check = await validate(url);
                        if (!check || !check.valid) reason = (check && check.reason) || "sin motivo";
                    } catch (err) {
                        reason = `Error validando la navegación: ${err.message}`;
                    }
                }
            }
            if (reason) blocked.push({ url, reason });
        }
        try {
            if (reason) await req.abort("blockedbyclient");
            else await req.continue();
        } catch (e) {
            // La petición ya terminó (página cerrada o navegación cancelada): nada que hacer.
        }
    });
    return blocked;
}

// Mensaje de error de la captura con respaldo: una navegación bloqueada se informa como la prevalidación
// informaba una redirección no permitida; si no, el error de Chromium con el motivo de la prevalidación.
export function fallbackError(message, blocked, preCheck) {
    if (blocked && blocked.length) return `Redireccion a URL no permitida: ${blocked[0].reason}`;
    if (preCheck && preCheck.guarded) return `${message} (pre-validación: ${preCheck.warning})`;
    return message;
}
