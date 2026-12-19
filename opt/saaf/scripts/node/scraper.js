#!/usr/bin/env node
// =============================================================
// SAAF Pro — scraper.js  (modificado Fase 2)
// Cambio: agrega response_time_ms al resultado JSON
// Ruta: /home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/scripts/node/scraper.js
// =============================================================

import puppeteer from "puppeteer";
import { execSync } from "child_process";
import fs from 'fs';
import os from 'os';
import path from 'path';
import dns from "dns/promises";
import net from 'net';
import { URL } from "url";
import { captureReviewEvidence } from "./review_evidence.js";
import { trackHttpDocument } from "./http_document.js";
import { preValidateRedirects } from "./prevalidate.js";
import { fallbackError, guardNavigation, networkFallback } from "./navigation_guard.js";

// ============================================
// 1. TODOS los logs van a stderr
// ============================================
function logToStderr(level, ...args) {
    const serialized = args.map(arg => {
        if (arg === undefined) return '[undefined]';
        if (arg === null) return '[null]';
        if (typeof arg === 'bigint') return `${arg.toString()}n`;
        if (typeof arg === 'symbol') return arg.toString();
        if (typeof arg === 'function') return `[Function: ${arg.name || 'anonymous'}]`;
        if (arg instanceof Error) return `${arg.name}: ${arg.message}\n${arg.stack || ''}`;
        if (typeof arg === 'object') {
            try {
                return JSON.stringify(arg, (_, val) => {
                    if (typeof val === 'bigint') return `${val.toString()}n`;
                    if (typeof val === 'symbol') return val.toString();
                    if (typeof val === 'undefined') return '[undefined]';
                    return val;
                });
            } catch (e) {
                return String(arg);
            }
        }
        return String(arg);
    }).join(' ');

    process.stderr.write(`[${level}] ${serialized}\n`, (err) => {
        //Silenciar error de escritura a stderr
    });
}

const log = {
    info: (...args) => logToStderr('INFO', ...args),
    warn: (...args) => logToStderr('WARN', ...args),
    error: (...args) => logToStderr('ERROR', ...args),
    debug: (...args) => logToStderr('DEBUG', ...args)
};

console.log = (...args) => log.info(...args);
console.error = (...args) => log.error(...args);
console.warn = (...args) => log.warn(...args);
console.info = (...args) => log.info(...args);
console.debug = (...args) => log.debug(...args);
console.trace = (...args) => log.debug(...args);


// ============================================
// 2. Validacion anti-SSRF (IPv4/IPv6 corregida)
// ============================================
function isPrivateIP(ip) {
    const h = ip.toLowerCase().replace(/^\[|\]$/g, '');

    // IPv4 loopback
    if (/^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
    // IPv4 link-local / metadata (169.254.0.0/16)
    if (/^169\.254\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
    // IPv4 RFC 1918
    if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
    if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
    if (/^172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
    // IPv4 0.0.0.0/8 (incluye 0.0.0.0)
    if (/^0\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h)) return true;

    // IPv6 loopback
    if (h === '::1' || h === '0:0:0:0:0:0:0:1') return true;
    // IPv6 unspecified
    if (h === '::' || h === '0:0:0:0:0:0:0:0') return true;
    // IPv6 link-local fe80::/10
    if (/^fe[89ab][0-9a-f]:/i.test(h)) return true;
    // IPv6 unique local fc00::/7
    if (/^f[cd][0-9a-f]{2}:/i.test(h)) return true;

    return false;
}

function validateUrl(rawUrl) {
    let parsed;
    try {
        parsed = new URL(rawUrl);
    } catch (e) {
        return { valid: false, reason: 'URL malformada', parsed: null };
    }
    if (!['http:', 'https:'].includes(parsed.protocol)) {
        return { valid: false, reason: `Protocolo no permitido: ${parsed.protocol}`, parsed: null };
    }
    if (parsed.username || parsed.password) {
        return { valid: false, reason: 'Credenciales embebidas en URL no permitidas', parsed: null };
    }
    const hostname = parsed.hostname.toLowerCase();
    if (['localhost', '0.0.0.0', '::1', '::'].includes(hostname)) {
        return { valid: false, reason: `Host bloqueado: ${hostname}`, parsed: null };
    }
    if (isPrivateIP(hostname)) {
        return { valid: false, reason: `IP bloqueada: ${hostname}`, parsed: null };
    }
    return { valid: true, parsed };
}

async function validateUrlWithDns(rawUrl) {
    const v = validateUrl(rawUrl);
    if (!v.valid) return v;
    const hostname = v.parsed.hostname;
    if (net.isIP(hostname)) {
        // Es IP directa, ya validada por isPrivateIP() en validateUrl()
        return { valid: true };
    }

    try {
        // Resolver A (IPv4) y AAAA (IPv6) en paralelo
        const [aRecords, aaaaRecords] = await Promise.all([
            dns.resolve(hostname, 'A').catch(() => []),
            dns.resolve(hostname, 'AAAA').catch(() => [])
        ]);
        const allIps = [...aRecords, ...aaaaRecords];
        if (allIps.length === 0) {
            return { valid: false, reason: `No se pudo resolver el hostname: sin registros A/AAAA` };
        }
        const blocked = allIps.find(ip => isPrivateIP(ip));
        if (blocked) {
            return { valid: false, reason: `hostname resuelve a IP privada (${blocked})` };
        }
        return { valid: true };
    } catch (dnsErr) {
        return { valid: false, reason: `Error en resolución DNS: ${dnsErr.message}` };
    }
}

// ============================================
// 3. Pre-validacion GET: prevalidate.js (anti-SSRF, cookies, 307/308)
// ============================================

// ============================================
// 4. Detectar Chromium
// ============================================
function getChromiumPath() {
    const executable = process.env.PUPPETEER_EXECUTABLE_PATH;
    if (executable && fs.existsSync(executable)) return executable;
    const configPath = new URL('../../config/chromium.path', import.meta.url);
    if (fs.existsSync(configPath)) {
        const savedPath = fs.readFileSync(configPath, 'utf-8').trim();
        if (savedPath && fs.existsSync(savedPath)) return savedPath;
    }
    const possiblePaths = [
        '/usr/bin/chromium-browser',
        '/usr/bin/chromium',
        '/snap/bin/chromium',
        '/usr/bin/google-chrome-stable',
        '/usr/bin/google-chrome'
    ];
    for (const p of possiblePaths) {
        if (fs.existsSync(p)) return p;
    }
    try {
        const whichResult = execSync('which chromium browser || which chromium || which google-chrome', {
            encoding: 'utf-8',
            stdio: ['ignore', 'pipe', 'ignore']
        }).trim();
        if (whichResult && fs.existsSync(whichResult)) return whichResult;
    } catch (e) {

    }
    return null;
}

// ============================================
// 5. Funcion principal
// MODIFICACION FASE 2: agrega response_time_ms al resultado JSON
// ============================================
(async () => {
    const rawUrl = process.argv[2];
    const detailed = process.argv.includes("--review-evidence", 3);
    if (!rawUrl) {
        const errorResult = {
            html: null, url: null, status_code: null,
            error: 'No URL provided', redirect_url: null,
            response_time_ms: null
        };
        process.stdout.write(Buffer.from(JSON.stringify(errorResult), 'utf-8'), () => {
            process.exit(1);
        });
        return;
    }

    // Validación inicial de la URL
    const initValidation = await validateUrlWithDns(rawUrl);
    if (!initValidation.valid) {
        log.warn(`URL rechazada: ${initValidation.reason}`);
        const errorResult = {
            html: null, url: rawUrl, status_code: null,
            error: `URL no permitida: ${initValidation.reason}`,
            redirect_url: null, response_time_ms: null
        };
        process.stdout.write(Buffer.from(JSON.stringify(errorResult), 'utf-8'), () => {
            process.exit(1);
        });
        return;
    }

    // Pre-validacion GET (detecta redirecciones no permitidas antes de lanzar Puppeteer)
    log.info(`Ejecutando pre-validacion GET para ${rawUrl}`);
    let preCheck = await preValidateRedirects(rawUrl, { maxRedirects: 5, timeoutMs: 10000, validate: validateUrlWithDns });
    // Sin respuesta por un fallo de red o TLS: Chromium lo intenta validando cada navegación (navigation_guard.js).
    const fallback = networkFallback(preCheck, rawUrl);
    if (fallback) {
        log.warn(`Pre-validación sin respuesta (${preCheck.reason}): se intenta con Chromium validando cada navegación`);
        preCheck = fallback;
    }
    if (preCheck.ok && preCheck.warning && !preCheck.guarded) {
        log.warn(`Pre-validación incompleta tras un 307/308 (${preCheck.warning}): Chromium sigue desde ${preCheck.startUrl}`);
    }
    if (!preCheck.ok) {
        log.warn(`Pre-validación fallida: ${preCheck.reason}`);
        const errorResult = {
            html: null, url: rawUrl, status_code: null,
            error: `Pre-validación fallida: ${preCheck.reason}`,
            redirect_url: null, response_time_ms: null
        };
        process.stdout.write(Buffer.from(JSON.stringify(errorResult), 'utf-8'), () => {
            process.exit(1);
        });
        return;
    }

    const finalUrl = preCheck.finalUrl || rawUrl;
    // Chromium empieza en el primer 307/308 de la cadena (ya validado), como antes de seguirlos, para recibir
    // las mismas cookies que la prevalidación y recorrer la misma cadena.
    const startUrl = preCheck.startUrl || finalUrl;
    if (finalUrl !== rawUrl) {
        log.info(`Pre-validación siguió redirección a: ${finalUrl}`);
        // Validar de nuevo la URL final por si acaso (aunque ya se hizo en cada paso)
        const finalValidation = await validateUrlWithDns(finalUrl);
        if (!finalValidation.valid) {
            const errorResult = {
                html: null, url: rawUrl, status_code: null,
                error: `URL final no permitida: ${finalValidation.reason}`,
                redirect_url: null, response_time_ms: null
            };
            process.stdout.write(Buffer.from(JSON.stringify(errorResult), 'utf-8'), () => {
                process.exit(1);
            });
            return;
        }
    }

    let result = {
        html: null, url: rawUrl,
        status_code: null, error: null, redirect_url: null,
        response_time_ms: null
    };
    let browser = null;
    let blockedNavigations = null;

    // Perfil de Chromium explicito. orchestrator.py lo crea en data/chrome_tmp y
    // lo pasa por SAAF_CHROME_PROFILE; si se ejecuta a mano, se crea aqui.
    // Sin esto Puppeteer crea /tmp/puppeteer_dev_chrome_profile-XXXX y, si el
    // proceso muere antes de browser.close(), el perfil queda en disco.
    const profileDir = process.env.SAAF_CHROME_PROFILE
        || fs.mkdtempSync(path.join(os.tmpdir(), 'saaf-chrome-'));

    const removeProfile = () => {
        try { fs.rmSync(profileDir, { recursive: true, force: true, maxRetries: 3 }); } catch (e) { }
    };
    // Cierre que nunca se queda colgado: espera 5 s a browser.close() y si no, SIGKILL.
    const closeBrowser = async () => {
        if (!browser) return;
        const b = browser;
        browser = null;
        const proc = b.process();
        try {
            await Promise.race([b.close(), new Promise(r => setTimeout(r, 5000))]);
        } catch (e) { }
        try { if (proc && proc.exitCode === null) proc.kill('SIGKILL'); } catch (e) { }
    };

    // Limite interno (menor que el timeout de orchestrator.py) para terminar
    // limpio en vez de ser matado desde Python.
    const HARD_LIMIT_MS = parseInt(process.env.SAAF_SCRAPER_INNER_TIMEOUT_MS || '45000', 10);
    const watchdog = setTimeout(async () => {
        log.warn(`Limite interno de ${HARD_LIMIT_MS} ms alcanzado, cerrando Chromium`);
        await closeBrowser();
        removeProfile();
        const timeoutResult = {
            html: null, url: rawUrl, status_code: null,
            error: `Timeout interno del scraper (${HARD_LIMIT_MS} ms)`,
            redirect_url: null, response_time_ms: null
        };
        process.stdout.write(Buffer.from(JSON.stringify(timeoutResult), 'utf-8'), () => {
            process.exit(1);
        });
    }, HARD_LIMIT_MS);
    for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
        process.once(sig, async () => { await closeBrowser(); removeProfile(); process.exit(1); });
    }

    try {
        const chromiumPath = getChromiumPath();
        const launchOptions = {
            headless: true,
            userDataDir: profileDir,
            args: [
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-logging',
                '--log-level=3',
                // Menos escritura en disco por cada pagina
                '--disk-cache-size=1',
                '--media-cache-size=1',
                '--disable-breakpad',
                '--disable-crash-reporter',
                '--no-first-run',
                '--disable-component-update'
            ],
            dumpio: false
        };
        if (chromiumPath) {
            launchOptions.executablePath = chromiumPath;
            log.info(`Using Chromium: ${chromiumPath}`);
        } else {
            log.warn('No system Chromium found, using puppeteer bundled');
        }

        browser = await puppeteer.launch(launchOptions);
        const page = await browser.newPage();
        // Solo en el respaldo: la prevalidación no validó las redirecciones, así que se valida cada navegación.
        blockedNavigations = preCheck.guarded ? await guardNavigation(page, validateUrlWithDns) : null;
        const pendingStyles = new Set();
        let failedStyles = 0;
        if (detailed) {
            await page.setViewport({width: 1366, height: 900});
            page.on("request", req => {
                if (req.resourceType() === "stylesheet") pendingStyles.add(req);
            });
            // Una hoja que responde con HTTP >=400 falla igual para cualquier visitante (no es un hueco de la
            // captura): solo cuentan las abortadas o con error de red y las que siguen pendientes.
            page.on("requestfinished", req => {
                pendingStyles.delete(req);
            });
            page.on("requestfailed", req => {
                if (pendingStyles.delete(req)) failedStyles++;
            });
        }

        const httpDocument = trackHttpDocument(page);

        const timeStart = Date.now();

        // Navegación con domcontentloaded y timeout reducido
        const response = await page.goto(startUrl, {
            waitUntil: 'domcontentloaded',
            timeout: 20000
        });

        const responseTimeMs = Date.now() - timeStart;

        // Espera adicional para contenido dinámico básico (SPA, lazy-load)
        // WARNING: sleep ciego de 3s agrava el DoS (mantiene recursos ocupados).
        // Mitigación: timeout global de 20s en page.goto() + este sleep acotado.
        // API page.waitForTimeout() está deprecada en Puppeteer v21+.
        await new Promise(resolve => setTimeout(resolve, 3000));
        // Respaldo: si la página intentó navegar (JS, meta refresh) a un destino no permitido, Chromium muestra su
        // página de error en lugar del sitio. No se analiza: la captura falla con el motivo (catch).
        if (blockedNavigations && blockedNavigations.length) throw new Error("navegación bloqueada");

        let finalPageUrl = page.url();
        // Proteccion contra about:blank u otros esquemas no HTTP/HTTPS
        if (finalPageUrl && !finalPageUrl.startsWith('http://') && !finalPageUrl.startsWith('https://')) {
            log.warn(`URL final no es HTTP/HTTPS: ${finalPageUrl}, se reemplaza por ${finalUrl}`);
            finalPageUrl = finalUrl;
        }
        // En los dos modos se informa la URL del documento final, también tras una navegación por JS
        // o meta refresh: es la página cuyo HTML se devuelve y se analiza.
        result.url = finalPageUrl;
        // Documento de la respuesta HTTP, tras las redirecciones HTTP y antes de cualquier navegación posterior.
        // Distingue un 301 a otro dominio (el contenido es del destino) de una navegación inyectada por JS.
        const served = httpDocument();
        result.http_url = (served && served.url) || (response && response.url()) || finalUrl;
        result.http_status = served ? served.status : (response ? response.status() : null);
        // URL tras las redirecciones que siguió la prevalidación (con el User-Agent de SAAF): una redirección a
        // otro dominio que solo ve Chromium no es del servidor para cualquier visitante.
        // Si la prevalidación no terminó la cadena (tras un 307/308), no se sabe dónde lleva el servidor: sin
        // prevalidated_url, url_utils.navigation_origin compara con http_url.
        result.prevalidated_url = preCheck.warning ? null : finalUrl;
        // Clave aditiva: la captura se hizo con el respaldo de Chromium tras un fallo de red o TLS.
        if (preCheck.guarded) result.prevalidation_fallback = preCheck.warning;
        result.status_code = response ? response.status() : null;
        result.html = await page.content();
        result.response_time_ms = responseTimeMs;

        if (detailed && result.status_code >= 200 && result.status_code < 300) {
            try {
                await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
                await new Promise(resolve => setTimeout(resolve, 300));
                await page.evaluate(() => window.scrollTo(0, 0));
                result.review = await captureReviewEvidence(page);
                result.review.css_gaps = failedStyles + pendingStyles.size;
                result.html = await page.content();
            } catch (err) {
                log.warn("No se pudo completar la inspección del DOM", err.name);
                result.review = {status: "unavailable"};
            }
        }

        // Obtener la cadena de redirecciones de Puppeteer y validar cada una
        if (response && response.request().redirectChain().length > 0) {
            const redirectChain = response.request().redirectChain();
            const lastRedirectUrl = redirectChain[redirectChain.length - 1].url();
            // Validar que la URL de la ultima redireccion no sea privada/maligna
            const redirectValidation = await validateUrlWithDns(lastRedirectUrl);
            if (redirectValidation.valid) {
                result.redirect_url = lastRedirectUrl;
            } else {
                log.warn(`Redireccion final invalida: ${redirectValidation.reason} - no se incluye en resultado`);
                result.redirect_url = null;
            }
        }

    } catch (err) {
        result.error = fallbackError(err.message, blockedNavigations, preCheck);
    } finally {
        clearTimeout(watchdog);
        await closeBrowser();
        removeProfile();
    }

    const output = JSON.stringify(result);
    process.stdout.write(Buffer.from(output, 'utf-8'), () => {
        process.exit(result.error ? 1 : 0);
    });
})();
