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
            if (["hidden", "collapse"].includes(own.visibility)) return "visibility";
            for (let el = anchor; el; el = el.parentElement) {
                const style = getComputedStyle(el);
                if (style.display === "none") return "display";
                if (Number(style.opacity) === 0) return "opacity";
                if (style.contentVisibility === "hidden") return "content-visibility";
                // Contenedor que recorta su contenido a 1 px o menos (height:0 / max-height:1px con overflow).
                if (el !== anchor && style.overflow !== "visible" && !["inline", "contents"].includes(style.display)
                    && (el.clientHeight <= 1 || el.clientWidth <= 1)) return "overflow";
                // Recorte con clip o clip-path en el enlace o en un ancestro posicionado (patrón sr-only).
                if ((el === anchor || ["absolute", "fixed"].includes(style.position))
                    && ((style.clip && style.clip !== "auto") || (style.clipPath && style.clipPath !== "none"))) {
                    const clipped = el.getBoundingClientRect();
                    if (clipped.width <= 1 || clipped.height <= 1) return "clip";
                }
            }
            const box = anchor.getBoundingClientRect();
            if (box.right + window.scrollX < 0 || box.bottom + window.scrollY < 0) return "offscreen";
            if (!box.width && !box.height && Number.parseFloat(own.fontSize) === 0) return "zero-size";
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
            return [{
                url: href && href !== "#" ? anchor.href.slice(0, 2000) : href,
                text: accessible(anchor),
                region,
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
