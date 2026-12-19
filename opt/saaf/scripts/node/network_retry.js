// Reintentos de la prevalidación (prevalidate.js) ante fallos de red o TLS.
//
// Un sitio que corta la negociación TLS (por ejemplo, «write EPROTO ... ssl3_read_bytes:reason(1000)»: una alerta
// fatal con el código 0 que suelen enviar cortafuegos o filtros delante del servidor) o que resetea la conexión
// puede responder bien unos segundos después, o con TLS 1.2. Por eso, ante esos fallos, la petición se repite
// una vez tras una pausa y, si el fallo sigue siendo de TLS, otra vez forzando TLS 1.2.
//
// Nunca se reintenta un destino rechazado por la validación anti-SSRF (eso no pasa por aquí) ni un timeout: el
// timeout ya consumió su tiempo y repetirlo superaría el límite interno de scraper.js. Ambos casos, y el fallo
// tras los reintentos, devuelven el error con network=true para que scraper.js pueda probar con Chromium
// validando cada navegación (navigation_guard.js).

// Códigos de error de Node que indican un corte de la conexión o de la negociación TLS.
const RETRYABLE_CODES = new Set([
    "EPROTO", "ECONNRESET", "EPIPE", "ECONNABORTED", "EAI_AGAIN",
    "ERR_SSL_WRONG_VERSION_NUMBER", "ERR_SSL_PROTOCOL_ERROR",
]);

export const TLS12 = Object.freeze({ minVersion: "TLSv1.2", maxVersion: "TLSv1.2" });

export function isTlsError(error) {
    if (!error) return false;
    const code = String(error.code || "");
    const message = String(error.message || error.error || "");
    return code === "EPROTO" || code.startsWith("ERR_SSL_") || code.startsWith("ERR_TLS_")
        || /\bssl\b|\btls\b|ssl3_|handshake|alert/i.test(message);
}

export function isTimeout(error) {
    return /timeout/i.test(String((error && (error.message || error.error)) || ""));
}

// Fallo de red o TLS: la conexión no llegó a dar una respuesta HTTP.
export function isNetworkError(error) {
    if (!error) return false;
    return RETRYABLE_CODES.has(String(error.code || "")) || isTlsError(error) || isTimeout(error)
        || ["ECONNREFUSED", "EHOSTUNREACH", "ENETUNREACH", "ENOTFOUND"].includes(String(error.code || ""));
}

// Fallo que merece repetir la petición: un corte rápido, no un timeout ni una conexión rechazada.
export function isRetryable(error) {
    if (!error || isTimeout(error)) return false;
    return RETRYABLE_CODES.has(String(error.code || "")) || isTlsError(error);
}

export function retryDelayMs(env = process.env) {
    const value = Number.parseInt(env.SAAF_PREVALIDATE_RETRY_MS ?? "2000", 10);
    return Number.isFinite(value) ? Math.min(Math.max(value, 0), 10000) : 2000;
}

const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));

// attempt(tlsOptions) hace una petición y devuelve {error, code} o la respuesta. Devuelve la última respuesta
// con «tries» (peticiones hechas) y, si hubo error, network=true cuando es de red o TLS.
export async function withNetworkRetry(attempt, { delayMs = retryDelayMs(), wait = sleep } = {}) {
    let res = await attempt(null);
    let tries = 1;
    if (res.error && isRetryable(res)) {
        await wait(delayMs);
        res = await attempt(null);
        tries++;
        if (res.error && isTlsError(res)) {
            res = await attempt(TLS12);
            tries++;
        }
    }
    if (res.error && isNetworkError(res)) res = { ...res, network: true };
    return { ...res, tries };
}
