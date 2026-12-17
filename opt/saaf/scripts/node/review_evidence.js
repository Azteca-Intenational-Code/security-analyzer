import { createHash } from "node:crypto";

const ZONE_EXCERPTS = ["header", "navigation", "footer"];
// Un corte con slice() puede dejar media pareja UTF-16 al final; Python no la puede guardar en UTF-8.
const LONE_HIGH = /[\uD800-\uDBFF]$/;

// La función que se evalúa en Chromium trabaja solo con el DOM presentado.
export async function captureReviewEvidence(page) {
    const evidence = await page.evaluate(() => {
        const clean = (text, limit) => (text || "").replace(/\s+/g, " ").trim().slice(0, limit)
            .replace(/[\uD800-\uDBFF]$/, "");
        const globalElement = (selectors) => Array.from(document.querySelectorAll(selectors))
            .find((element) => !element.closest("main, article, aside"));
        // Ancestro común de varios elementos (el propio elemento si solo hay uno).
        const commonAncestor = (elements) => {
            let node = elements[0] || null;
            while (node && !elements.every((element) => node.contains(element))) node = node.parentElement;
            return node;
        };
        // El cuerpo por prioridad de selector, no por orden del documento: <main> antes que el #content del tema
        // (Underscores, Astra, GeneratePress); #main-content o los <article> del listado sin <main> (Divi).
        const mainRegion = () => {
            for (const selectors of ["main", '[role="main"]', "#main, #main-content, #primary", "#content"]) {
                const found = document.querySelector(selectors);
                if (found) return found;
            }
            const articles = Array.from(document.querySelectorAll("article"));
            const common = commonAncestor(articles);
            return common && common !== document.body && common !== document.documentElement ? common
                : articles[0] || null;
        };
        const regions = {
            header: globalElement('header, [role="banner"], #masthead, #site-header'),
            navigation: globalElement('nav, [role="navigation"]'),
            main: mainRegion(),
            footer: globalElement('footer, [role="contentinfo"], #colophon, #site-footer'),
        };
        const regionOf = (element) => {
            const key = ["footer", "navigation", "header", "main"].find((name) => regions[name]?.contains(element))
                || "body";
            // Una barra lateral dentro del cuerpo no es el contenido de la página.
            const aside = key === "main" ? element.closest("aside") : null;
            return aside && aside !== regions.main && regions.main.contains(aside) ? "body" : key;
        };
        const visibility = (anchor) => {
            const own = getComputedStyle(anchor);
            // Un descendiente con visibility:visible se ve aunque el enlace no: el enlace no está oculto.
            // Solo si se pinta: con tamaño, dentro de la página y sin opacidad 0 ni recorte en el camino al enlace.
            // clip solo recorta un elemento absoluto o fijo; clip-path, según su forma (inset(0 round 4px) solo
            // redondea las esquinas). Vacío: 1 px o menos de ancho o de alto.
            const emptyClip = (el, style) => {
                const box = el.getBoundingClientRect();
                if (["absolute", "fixed"].includes(style.position) && style.clip && style.clip !== "auto") {
                    const sides = (style.clip.match(/rect\(([^)]*)\)/) || [, ""])[1].split(/[\s,]+/);
                    const at = (i, auto) => (sides[i] === "auto" || sides[i] === undefined
                        ? auto : parseFloat(sides[i]));
                    if (at(1, box.width) - at(3, 0) <= 1 || at(2, box.height) - at(0, 0) <= 1) return true;
                }
                const path = style.clipPath || "none";
                if (path === "none") return false;
                const inset = path.match(/^inset\(([^)]*)\)/);
                if (inset) {
                    const parts = inset[1].split(/\s+round\s+/)[0].trim().split(/\s+/);
                    const [t, r = t, b = t, l = r] = parts;
                    const size = (v, total) => (v.endsWith("%") ? parseFloat(v) * total / 100 : parseFloat(v) || 0);
                    return box.width - size(l, box.width) - size(r, box.width) <= 1
                        || box.height - size(t, box.height) - size(b, box.height) <= 1;
                }
                return /^(circle|ellipse)\(0(px|%)?[\s)]/.test(path);
            };
            // Cajas del texto propio de un elemento: el texto puede desbordar una caja sin tamaño (width:0).
            const range = document.createRange();
            const textRects = (el) => Array.from(el.childNodes).filter((n) => n.nodeType === 3 && n.data.trim())
                .flatMap((n) => { range.selectNodeContents(n); return Array.from(range.getClientRects()); });
            const onPage = (r) => r.width > 1 && r.height > 1 && r.right + window.scrollX > 0
                && r.bottom + window.scrollY > 0;
            // ¿Llega a verse lo que pinta el elemento? Sin opacidad 0, recorte vacío ni contenedor recortado a 1 px
            // entre él y el enlace (own: el propio elemento también recorta lo que contiene, como su texto).
            const reaches = (from, own) => {
                for (let el = from; el && el !== anchor; el = el.parentElement) {
                    const style = getComputedStyle(el);
                    if (Number(style.opacity) === 0 || emptyClip(el, style)) return false;
                    if ((own || el !== from) && style.overflow !== "visible") {
                        const clip = el.getBoundingClientRect();
                        if (clip.width <= 1 || clip.height <= 1) return false;
                    }
                }
                return true;
            };
            // Color calculado casi transparente (alfa por debajo de 0,1, como el editor): «transparent», rgba(…, a) o
            // una función con «/ a)» (oklch(), lab(), el color() que da color-mix()…).
            const transparent = (color) => {
                if (color === "transparent") return true;
                const number = "(none|[\\d.]+(?:e[-+]?\\d+)?)";
                const found = new RegExp(`^rgba\\(.*,\\s*${number}\\)$`, "i").exec(color)
                    || new RegExp(`\\/\\s*${number}(%?)\\s*\\)$`, "i").exec(color);
                if (!found) return false;
                const alpha = found[1].toLowerCase() === "none" ? 0 : Number(found[1]);
                return alpha / (found[2] ? 100 : 1) < 0.1;
            };
            // ¿El texto del elemento no se pinta? Con un relleno casi transparente (-webkit-text-fill-color, que sin
            // declarar es el color) aún lo pintan un trazo, una sombra, un énfasis, un fondo recortado al texto (el
            // texto con degradado) o, en svg, su fill o su stroke.
            const unpainted = (el, style) => {
                const none = (paint) => paint === "none" || transparent(paint);
                if (el instanceof SVGElement) return none(style.fill) && none(style.stroke);
                if (!transparent(style.webkitTextFillColor || style.color)) return false;
                if (style.textShadow !== "none" || (style.textEmphasisStyle || "none") !== "none") return false;
                if (parseFloat(style.webkitTextStrokeWidth) > 0 && !transparent(style.webkitTextStrokeColor)) return false;
                for (let up = el; up; up = up.parentElement) {
                    const own = getComputedStyle(up);
                    if (own.backgroundClip === "text" || own.webkitBackgroundClip === "text") return false;
                }
                return true;
            };
            // ¿Algo del contenido del enlace (texto, imagen) se ve dentro de la página? Solo texto visible, con
            // color y que llega a verse. Si el enlace tiene texto con cajas, decide ese texto: un píxel o una imagen
            // fija en la página no muestran el texto que el editor dejaría a la vista al quitar las etiquetas.
            const contentOnPage = () => {
                const walker = document.createTreeWalker(anchor, NodeFilter.SHOW_TEXT);
                let text = false;
                for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                    if (!node.data.trim()) continue;
                    range.selectNodeContents(node);
                    const rects = Array.from(range.getClientRects());
                    text ||= rects.length > 0;
                    const style = getComputedStyle(node.parentElement);
                    if (style.visibility !== "visible" || unpainted(node.parentElement, style)) continue;
                    if (rects.some(onPage) && reaches(node.parentElement, true)) return true;
                }
                return !text && Array.from(anchor.querySelectorAll("img, svg, video, canvas, picture, input"))
                    .some((media) => getComputedStyle(media).visibility === "visible"
                        && onPage(media.getBoundingClientRect()) && reaches(media, false));
            };
            const painted = (child) => {
                const spills = getComputedStyle(child).overflow === "visible";
                if (![child.getBoundingClientRect(), ...(spills ? textRects(child) : [])].some(onPage)) return false;
                return reaches(child, false);
            };
            const shown = () => Array.from(anchor.querySelectorAll("*")).some((child) =>
                getComputedStyle(child).visibility === "visible" && painted(child)
                && (child.textContent.trim() || child.matches("img, svg, video, canvas, picture, input")));
            // Texto del enlace en el flujo (no en un elemento absoluto o fijo, que puede salir de su recorte):
            // "painted" si alguna línea tiene área y su elemento es visible, "empty" si solo tiene cajas sin área
            // (font-size:0), "" si no hay. El texto sin caja (noscript, script, style, display:none) no cuenta.
            const flowText = (el) => {
                const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                const range = document.createRange();
                let found = "";
                for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                    if (!node.data.trim()) continue;
                    range.selectNodeContents(node);
                    const rects = Array.from(range.getClientRects());
                    if (!rects.length) continue;
                    let escaped = false;
                    for (let up = node.parentElement; up && up !== el; up = up.parentElement) {
                        if (["absolute", "fixed"].includes(getComputedStyle(up).position)) { escaped = true; break; }
                    }
                    if (escaped) continue;
                    if (getComputedStyle(node.parentElement).visibility === "visible"
                        && rects.some((rect) => rect.width > 0 && rect.height > 0)) return "painted";
                    found = "empty";
                }
                return found;
            };
            // Un descendiente absoluto o fijo con tamaño sale del recorte del enlace (tarjeta con imagen absoluta).
            const escapes = (el) => Array.from(el.querySelectorAll("*")).some((child) => {
                if (!["absolute", "fixed"].includes(getComputedStyle(child).position)) return false;
                const box = child.getBoundingClientRect();
                return box.width > 1 && box.height > 1;
            });
            // Texto que se pinta en el flujo: queda recortado aunque otro descendiente salga del recorte (un píxel
            // absoluto). Texto sin área (font-size:0): el enlace se ve si algo sale del recorte (la imagen de una
            // tarjeta) y no, si nada sale.
            const clipsText = (el) => {
                const text = flowText(el);
                return text === "painted" || (text === "empty" && !escapes(el));
            };
            if (["hidden", "collapse"].includes(own.visibility) && !shown()) return "visibility";
            for (let el = anchor; el; el = el.parentElement) {
                const style = getComputedStyle(el);
                if (style.display === "none") return "display";
                if (Number(style.opacity) === 0) return "opacity";
                if (style.contentVisibility === "hidden") return "content-visibility";
                // Recorte con clip o clip-path en el enlace o en un ancestro posicionado (patrón sr-only).
                if ((el === anchor || ["absolute", "fixed"].includes(style.position))
                    && ((style.clip && style.clip !== "auto") || (style.clipPath && style.clipPath !== "none"))) {
                    const clipped = el.getBoundingClientRect();
                    if (clipped.width <= 1 || clipped.height <= 1 || emptyClip(el, style)) return "clip";
                }
                // El enlace o un contenedor que recorta su contenido a 1 px o menos (height:0 / max-height:1px con
                // overflow). Un enlace en línea no recorta: su clientHeight es 0. En el propio enlace solo cuenta
                // si recorta algo: una imagen absoluta que se sale de su caja o una imagen diferida aún sin tamaño
                // no quedan recortadas.
                if (style.overflow !== "visible" && !["inline", "contents"].includes(style.display)
                    && ((el.clientHeight <= 1 && (el !== anchor || el.scrollHeight > el.clientHeight || clipsText(el)))
                        || (el.clientWidth <= 1 && (el !== anchor || el.scrollWidth > el.clientWidth || clipsText(el))))) {
                    return "overflow";
                }
            }
            const box = anchor.getBoundingClientRect();
            // Fuera de la página o sin tamaño, salvo que algo de dentro se pinte en la página (texto que desborda
            // con letter-spacing o columnas, un elemento movido con offset-path o un <dialog> absoluto).
            if ((box.right + window.scrollX < 0 || box.bottom + window.scrollY < 0) && !contentOnPage()) {
                return "offscreen";
            }
            if (!box.width && !box.height && Number.parseFloat(own.fontSize) === 0 && !contentOnPage()) {
                return "zero-size";
            }
            return "";
        };
        const accessible = (element) => clean(element.getAttribute("aria-label")
            || (element.getAttribute("aria-labelledby") || "").split(/\s+/)
                .filter(Boolean).map((id) => document.getElementById(id)?.textContent || "").join(" ").trim()
            || element.textContent?.trim()
            || Array.from(element.querySelectorAll("img[alt]")).map((img) => img.alt).join(" ").trim()
            || element.getAttribute("title"), 240);
        // Sección del cuerpo: último h2/h3/h4 anterior al enlace en el orden del documento.
        const sections = new Map();
        if (regions.main) {
            const walker = document.createTreeWalker(regions.main, NodeFilter.SHOW_ELEMENT);
            let current = null;
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (node.matches("h2, h3, h4")) current = clean(node.textContent, 80) || current;
                else if (node.matches("a[href]")) sections.set(node, current);
            }
        }
        // El extracto del cuerpo omite el título y la cabecera de la entrada sin tocar la página.
        const excluded = 'h1, .entry-header, .entry-meta, nav, [role="navigation"], .breadcrumb, .breadcrumbs, '
            + '#breadcrumbs, .yoast-breadcrumbs, .rank-math-breadcrumb, [aria-label*="breadcrumb" i]';
        const mainExcerpt = (main) => {
            if (!main) return "";
            let text = clean(main.innerText || main.textContent, 200000);
            let cursor = 0;
            const outer = Array.from(main.querySelectorAll(excluded)).filter((el) => {
                const parent = el.parentElement?.closest(excluded);
                return !parent || !main.contains(parent);
            });
            for (const el of outer) {
                const part = clean(el.innerText, 20000);
                const at = part ? text.indexOf(part, cursor) : -1;
                if (at < 0) continue;
                text = text.slice(0, at) + text.slice(at + part.length);
                cursor = at;
            }
            return clean(text, 1500);
        };
        const anchors = Array.from(document.querySelectorAll("a[href]"));
        const links = anchors.slice(0, 2500).flatMap((anchor) => {
            const href = (anchor.getAttribute("href") || "").trim();
            if (href.length > 2000 || !/^https?:/i.test(anchor.href) && href && href !== "#") return [];
            const region = regionOf(anchor);
            const widget = anchor.closest("[data-widget_type][data-id], .widget[id]");
            const widgetId = widget?.getAttribute("data-id") || widget?.id || "";
            const elementorDocument = anchor.closest("[data-elementor-id]");
            const documentId = elementorDocument?.getAttribute("data-elementor-id");
            const elementorWidget = anchor.closest('.elementor-element[data-element_type="widget"][data-id], .elementor-widget[data-id]');
            return [{
                url: href && href !== "#" ? anchor.href.slice(0, 2000) : href,
                text: accessible(anchor),
                region,
                widget: /^[a-z0-9_-]{1,64}$/i.test(widgetId) ? widgetId : null,
                elementor: elementorWidget && elementorWidget.closest("[data-elementor-id]") === elementorDocument
                    && /^[1-9][0-9]{0,9}$/.test(documentId || "")
                    && /^[a-z0-9_-]{1,64}$/i.test(elementorWidget.dataset.id)
                    ? {document: Number(documentId), widget: elementorWidget.dataset.id} : null,
                hidden: visibility(anchor),
                post_link: Boolean(anchor.closest(".entry-title, .wp-block-post-title, .wp-block-latest-posts__post-title")
                    || (anchor.closest("article") && anchor.closest("h1, h2, h3"))),
                section: region === "main" ? sections.get(anchor) ?? null : null,
            }];
        });
        const ctas = Array.from(document.querySelectorAll("a[href], button, [role='button']"))
            .map((el) => ({text: accessible(el),
                           href: (el.getAttribute("href") || "").slice(0, 250).replace(/[\uD800-\uDBFF]$/, ""),
                           region: regionOf(el)}))
            .filter((item) => /^(tel|mailto):/i.test(item.href) || /\b(call now|llama ahora|contact us|contáctanos|request a quote|get a quote)\b/i.test(item.text));
        const meta = document.querySelector('meta[property="article:modified_time"], meta[property="og:updated_time"], meta[itemprop="dateModified"], time[itemprop="dateModified"]');
        return {
            status: "ok",
            base_uri: document.baseURI,
            links_complete: anchors.length <= 2500 && !anchors.some(a =>
                /^https?:/i.test(a.href) && (a.href.length > 2000 || a.getAttribute("href").length > 2000)),
            viewport: {width: window.innerWidth, height: window.innerHeight},
            zones: Object.fromEntries(Object.entries(regions).map(([key, el]) => [key, Boolean(el)])),
            region_text: Object.fromEntries(Object.entries(regions).filter(([, el]) => el).map(([key, el]) => [
                key, clean(el.innerText || el.textContent, 200000),
            ])),
            title: clean(document.title, 240),
            heading: clean((regions.main || document).querySelector("h1")?.textContent, 240),
            main_excerpt: mainExcerpt(regions.main),
            subheadings: Array.from(regions.main?.querySelectorAll("h2, h3") || [])
                .map((el) => clean(el.textContent, 160)).filter(Boolean).slice(0, 20),
            modified: meta ? {
                value: clean(meta.getAttribute("content") || meta.getAttribute("datetime"), 72),
                source: meta.getAttribute("property") || meta.getAttribute("itemprop") || "HTML",
            } : null,
            links,
            link_count: anchors.length,
            truncated: anchors.length > 2500,
            last_cta: ctas.length ? ctas.at(-1) : null,
        };
    });
    const { region_text, ...result } = evidence;
    result.region_hashes = Object.fromEntries(Object.entries(region_text).map(([name, text]) => {
        const links = result.links.filter((link) => link.region === name).map(({url, text}) => [url, text]);
        const hash = createHash("sha256").update(JSON.stringify([text, links])).digest("hex");
        return [name, hash];
    }));
    result.zone_excerpts = Object.fromEntries(ZONE_EXCERPTS.filter((name) => name in region_text)
        .map((name) => [name, region_text[name].slice(0, 2000).replace(LONE_HIGH, "").trimEnd()]));
    return result;
}
