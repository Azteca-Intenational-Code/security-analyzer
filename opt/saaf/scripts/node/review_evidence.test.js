import assert from "node:assert/strict";
import { test } from "node:test";
import puppeteer from "puppeteer";
import { captureReviewEvidence } from "./review_evidence.js";

test("Chromium finds hidden CSS links and checks the rendered page regions", async (t) => {
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());
    const page = await browser.newPage();
    const style = encodeURIComponent(".off { display: none }");
    await page.setContent(
        '<!doctype html><html><head><title>Fence services</title>'
        + '<meta property="article:modified_time" content="2026-10-07T05:01:46Z">'
        + '<link rel="stylesheet" href="data:text/css,' + style + '"></head>'
        + '<body><header><nav><a href="https://example.org/home" aria-label="Home"></a> Menu principal</nav></header>'
        + '<main><div class="entry-header"><h1>Fence services</h1><div class="entry-meta">Por Admin</div></div>'
        + '<p>Intro <a href="https://example.org/intro">Intro link</a></p>'
        + '<div class="off"><a href="https://example.org/review">Review</a></div>'
        + '<h2>Precios por material</h2><p>Detalle del presupuesto. <a href="https://example.org/oak-park/">Forest Park</a></p>'
        + '<article><h2><a href="https://example.org/article">Article</a></h2></article>'
        + '<h3>Zonas de servicio</h3><p><a href="https://example.org/la-grange/">Burr Ridge</a></p></main>'
        + '<footer>Pie del sitio <a href="https://example.org/privacy">Privacy</a> <a href="tel:5550100">CALL NOW</a></footer>'
        + '</body></html>',
        {waitUntil: "load"},
    );
    const evidence = await captureReviewEvidence(page);
    const byUrl = (suffix) => evidence.links.find((link) => link.url.endsWith(suffix));
    assert.deepEqual(evidence.zones, {header: true, navigation: true, main: true, footer: true});
    assert.ok(evidence.region_hashes.footer);
    assert.equal(evidence.last_cta.text, "CALL NOW");
    assert.equal(evidence.last_cta.region, "footer");
    assert.equal(evidence.modified.value, "2026-10-07T05:01:46Z");
    assert.equal(byUrl("/review").hidden, "display");
    assert.equal(byUrl("/home").text, "Home");
    assert.equal(byUrl("/article").post_link, true);

    // Sección: último h2/h3/h4 previo dentro de main; null fuera de main o sin encabezado previo.
    assert.equal(byUrl("/intro").section, null);
    assert.equal(byUrl("/oak-park/").section, "Precios por material");
    assert.equal(byUrl("/article").section, "Article");
    assert.equal(byUrl("/la-grange/").section, "Zonas de servicio");
    assert.equal(byUrl("/home").section, null);
    assert.equal(byUrl("/privacy").section, null);

    // El extracto del cuerpo omite el H1 y la cabecera de la entrada.
    assert.ok(!evidence.main_excerpt.includes("Fence services"), evidence.main_excerpt);
    assert.ok(!evidence.main_excerpt.includes("Por Admin"), evidence.main_excerpt);
    assert.ok(evidence.main_excerpt.startsWith("Intro Intro link"), evidence.main_excerpt);
    assert.ok(evidence.main_excerpt.includes("Detalle del presupuesto."));
    assert.ok(!evidence.main_excerpt.includes("Review"), "El texto oculto no forma parte del extracto.");
    assert.equal(evidence.heading, "Fence services");
    assert.deepEqual(evidence.subheadings, ["Precios por material", "Article", "Zonas de servicio"]);

    // Extractos de las zonas globales presentes.
    assert.deepEqual(Object.keys(evidence.zone_excerpts).sort(), ["footer", "header", "navigation"]);
    assert.equal(evidence.zone_excerpts.navigation, "Menu principal");
    assert.ok(evidence.zone_excerpts.footer.startsWith("Pie del sitio"));
    assert.ok(evidence.zone_excerpts.footer.includes("CALL NOW"));
    assert.equal(evidence.region_text, undefined);
});

test("Zone excerpts only include present zones and stay within their limits", async (t) => {
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());
    const page = await browser.newPage();
    const long = "Texto extenso del pie. ".repeat(200);
    await page.setContent(
        '<!doctype html><html><head><title>Solo cuerpo</title></head><body>'
        + '<main><h1>Solo cuerpo</h1><p>' + "Contenido principal. ".repeat(150) + '</p>'
        + '<button>Request a quote</button></main><footer>' + long + '</footer></body></html>',
        {waitUntil: "load"},
    );
    const evidence = await captureReviewEvidence(page);
    assert.deepEqual(Object.keys(evidence.zone_excerpts), ["footer"]);
    assert.ok(evidence.zone_excerpts.footer.length <= 2000);
    assert.ok(evidence.main_excerpt.length <= 1500);
    assert.ok(evidence.main_excerpt.startsWith("Contenido principal."));
    assert.deepEqual(evidence.subheadings, []);
    assert.deepEqual(evidence.last_cta, {text: "Request a quote", href: "", region: "main"});
});

const LONE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

test("Cuts never leave half of a UTF-16 pair (Python cannot store it)", async (t) => {
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());
    const page = await browser.newPage();
    const cut = "x".repeat(239) + "📞 más";
    await page.setContent(
        '<!doctype html><html><head><title>' + cut + '</title></head><body>'
        + '<main><h1>Cuerpo</h1><a href="https://example.org/a">' + cut + '</a></main>'
        + '<footer>' + "y".repeat(1999) + '📞 <a href="tel:' + "1".repeat(245) + '📞">CALL NOW</a></footer>'
        + '</body></html>',
        {waitUntil: "load"},
    );
    const evidence = await captureReviewEvidence(page);
    assert.equal(evidence.title, "x".repeat(239));
    assert.equal(evidence.links.find((link) => link.url.endsWith("/a")).text, "x".repeat(239));
    assert.equal(evidence.zone_excerpts.footer, "y".repeat(1999));
    assert.equal(evidence.last_cta.href, "tel:" + "1".repeat(245));
    assert.ok(!LONE.test(JSON.stringify(evidence)));
});

test("The body is chosen by selector priority and sidebars are not body content", async (t) => {
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());
    const page = await browser.newPage();
    const post = (n) => '<article><h2 class="entry-title"><a href="https://example.org/post-' + n + '">Post ' + n
        + '</a></h2></article>';
    // Listado tipo Divi sin <main>, #main ni #content: el cuerpo es el ancestro común de los <article>.
    await page.setContent(
        '<!doctype html><html><body><header><a href="https://example.org/">Inicio</a></header>'
        + '<div class="et_pb_posts">' + [1, 2, 3].map(post).join("") + '</div>'
        + '<footer><a href="https://example.org/privacy">Privacy</a></footer></body></html>',
        {waitUntil: "load"},
    );
    let evidence = await captureReviewEvidence(page);
    assert.deepEqual(evidence.links.filter((link) => link.region === "main").map((link) => link.url),
        ["https://example.org/post-1", "https://example.org/post-2", "https://example.org/post-3"]);

    // Tema tipo Underscores/Astra: #content envuelve main#main y la barra lateral.
    await page.setContent(
        '<!doctype html><html><body><div id="content"><main id="main">' + post(1)
        + '<aside class="inline"><a href="https://example.org/inner-aside">Relacionado</a></aside></main>'
        + '<aside id="secondary"><ul class="wp-block-latest-posts"><li>'
        + '<a class="wp-block-latest-posts__post-title" href="https://example.org/sidebar-post">Lateral</a>'
        + '</li></ul></aside></div></body></html>',
        {waitUntil: "load"},
    );
    evidence = await captureReviewEvidence(page);
    const region = (suffix) => evidence.links.find((link) => link.url.endsWith(suffix)).region;
    assert.equal(region("/post-1"), "main");
    assert.equal(region("/sidebar-post"), "body");
    assert.equal(region("/inner-aside"), "body");
});

test("Links clipped by an overflow container or a clip rectangle count as hidden", async (t) => {
    const browser = await puppeteer.launch({headless: true});
    t.after(() => browser.close());
    const page = await browser.newPage();
    await page.setContent(
        '<!doctype html><html><body><main>'
        + '<div style="height:0;overflow:hidden"><a href="https://example.org/zero">casino</a></div>'
        + '<div style="max-height:1px;overflow:hidden"><a href="https://example.org/max">casino</a></div>'
        + '<a style="position:absolute;clip:rect(0 0 0 0);width:1px;height:1px;overflow:hidden" '
        + 'href="https://example.org/clip">casino</a>'
        + '<div style="overflow:hidden"><a href="https://example.org/visible">Visible</a></div>'
        + '<span style="overflow:hidden"><a href="https://example.org/inline">Inline</a></span>'
        + '</main></body></html>',
        {waitUntil: "load"},
    );
    const evidence = await captureReviewEvidence(page);
    const hidden = Object.fromEntries(evidence.links.map((link) => [link.url.split("/").pop(), link.hidden]));
    assert.deepEqual(hidden, {zero: "overflow", max: "overflow", clip: "clip", visible: "", inline: ""});
});
