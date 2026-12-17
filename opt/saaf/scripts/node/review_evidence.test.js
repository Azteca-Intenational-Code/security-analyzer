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
        + '<div data-elementor-id="19"><div data-elementor-id="42">'
        + '<div class="off elementor-widget" data-widget_type="text.default" data-id="footer42">'
        + '<a href="https://example.org/review">Review</a></div></div></div>'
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
    assert.equal(byUrl("/review").widget, "footer42");
    assert.deepEqual(byUrl("/review").elementor, {document: 42, widget: "footer42"});
    assert.equal(byUrl("/intro").elementor, null);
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
        + '<a style="display:block;height:0;overflow:hidden" href="https://example.org/self">casino</a>'
        + '<a style="display:inline-block;overflow:hidden" href="https://example.org/shown">Visible</a>'
        // Una tarjeta: la imagen absoluta no la recorta el enlace, que no está posicionado y mide 0 de alto.
        + '<div style="position:relative;height:220px"><a style="display:block;overflow:hidden" '
        + 'href="https://example.org/card"><img alt="Tarjeta" style="position:absolute;top:0;left:0;width:300px;'
        + 'height:200px" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a></div>'
        // La misma tarjeta con una etiqueta de texto de tamaño 0: la imagen se sale del recorte y el enlace se ve.
        + '<div style="position:relative;height:220px"><a style="display:block;height:0;overflow:hidden;'
        + 'font-size:0" href="https://example.org/cardfz"><img alt="Tarjeta" style="position:absolute;top:0;'
        + 'left:0;width:300px;height:200px" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">Ver más</a></div>'
        // Una etiqueta absoluta sin tamaño ni recorte propio: su texto desborda la caja y se ve.
        + '<div style="position:relative;height:40px"><a style="display:block;height:0;overflow:hidden" '
        + 'href="https://example.org/abslabel"><span style="position:absolute;top:0;left:0;width:0;height:0;'
        + 'white-space:nowrap">Ver más</span></a></div>'
        // Una imagen diferida que aún no tiene tamaño.
        + '<a style="display:block;overflow:hidden" href="https://example.org/lazy"><img alt="" loading="lazy" '
        + 'style="display:block" src="data:,"></a>'
        // visibility:hidden con un descendiente visible: el enlace se ve.
        + '<span style="visibility:hidden"><a href="https://example.org/child">casino '
        + '<span style="visibility:visible">Visible</span></a></span>'
        + '<a style="visibility:hidden" href="https://example.org/invisible">casino <span>oculto</span></a>'
        // un descendiente con visibility:visible que no se pinta (tamaño 0, fuera de la página, opacidad 0)
        + '<a style="visibility:hidden" href="https://example.org/font0">casino <span style="visibility:visible;'
        + 'font-size:0">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/away">casino <span style="visibility:visible;'
        + 'position:absolute;left:-9999px">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/transparent">casino <span style="visibility:visible;'
        + 'opacity:0">x</span></a>'
        // recorte propio con texto que no desborda su caja de líneas (font-size:0, margen negativo)
        + '<a style="display:block;height:0;overflow:hidden;font-size:0" href="https://example.org/fz">casino</a>'
        + '<a style="display:block;height:0;overflow:hidden" href="https://example.org/up"><span style="display:block;'
        + 'margin-top:-40px">casino</span></a>'
        // un hijo visible con esquinas redondeadas o con un clip que no aplica (no está posicionado) se pinta;
        // uno absoluto con un clip vacío, o con clip-path:inset(50%), no
        + '<a style="visibility:hidden" href="https://example.org/rounded">casino <span style="visibility:visible;'
        + 'display:inline-block;clip-path:inset(0 round 4px)">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/staticclip">casino <span style="visibility:visible;'
        + 'clip:rect(0 0 0 0)">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/absclip">casino <span style="visibility:visible;'
        + 'position:absolute;clip:rect(0 0 0 0);width:40px;height:20px">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/inset50">casino <span style="visibility:visible;'
        + 'display:inline-block;clip-path:inset(50%)">x</span></a>'
        // los porcentajes de inset() son del ancho: en 300 px, inset(0 50%) no deja nada e inset(0 10%), 240 px
        + '<a style="visibility:hidden" href="https://example.org/insetwide">casino <span style="visibility:visible;'
        + 'display:inline-block;width:300px;clip-path:inset(0 50%)">x</span></a>'
        + '<a style="visibility:hidden" href="https://example.org/insetten">casino <span style="visibility:visible;'
        + 'display:inline-block;width:300px;clip-path:inset(0 10%)">x</span></a>'
        // margen negativo con un píxel absoluto que sale del recorte: el texto sigue recortado
        + '<a style="display:block;height:0;overflow:hidden" href="https://example.org/uppixel"><span style="display:block;'
        + 'margin-top:-40px">casino</span><img style="position:absolute;width:2px;height:2px" '
        + 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a>'
        // una imagen diferida sin tamaño con texto que no se pinta (noscript, display:none): no recorta nada
        + '<a style="display:block;overflow:hidden" href="https://example.org/lazynoscript"><img alt="" loading="lazy" '
        + 'style="display:block" src="data:,"><noscript><img src="a.jpg"></noscript>'
        + '<span style="display:none">Ver galeria</span></a>'
        // un hijo visible sin tamaño cuyo texto desborda se ve (all:initial devuelve visibility:visible)
        + '<a style="visibility:hidden" href="https://example.org/spill">casino <span style="all:initial;'
        + 'display:inline-block;width:0;white-space:nowrap">Visible</span></a>'
        // fuera de la página, pero letter-spacing o un <dialog> absoluto devuelven el texto a la vista
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/spaced">casino <span style="'
        + 'display:inline-block;width:0;white-space:nowrap"><span style="letter-spacing:10100px">I</span>Visible'
        + '</span></a></div>'
        + '<div><a style="font-size:0" href="https://example.org/dialog">casino<dialog open><font size="5">Visible'
        + '</font></dialog></a></div>'
        // fuera de la página con un elemento vacío o invisible en la página: sigue oculto
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaypixel">casino<span style="'
        + 'visibility:hidden;position:fixed;top:0;left:0;width:5px;height:5px"></span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayimg">casino<img style="'
        + 'visibility:hidden;position:fixed;top:0;left:0;width:5px;height:5px" '
        + 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a></div>'
        // fuera de la página con algo en ella que no muestra el texto: opacidad 0, color transparente o un píxel
        // transparente fijo de 2 px
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayop0">casino<span style="'
        + 'position:fixed;top:0;left:0;opacity:0">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaytransp">casino<span style="'
        + 'position:fixed;top:0;left:0;color:transparent">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayoklch">casino<span style="'
        + 'position:fixed;top:0;left:0;color:oklch(0.5 0.1 100 / 0)">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaymix">casino<span style="'
        + 'position:fixed;top:0;left:0;color:color-mix(in srgb, red 0%, transparent)">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayfill">casino<span style="'
        + 'position:fixed;top:0;left:0;-webkit-text-fill-color:transparent">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayfaint">casino<span style="'
        + 'position:fixed;top:0;left:0;color:rgb(0 0 0 / 5%)">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaynone">casino<span style="'
        + 'position:fixed;top:0;left:0;color:oklch(0 0 0 / none)">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayexp">casino<span style="'
        + 'position:fixed;top:0;left:0;color:lab(0 0 0 / 1e-7)">casino</span></a></div>'
        // con relleno transparente, un trazo, una sombra, un fondo recortado al texto o el fill de svg lo pintan
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaystroke">casino<span style="'
        + 'position:fixed;top:0;left:0;-webkit-text-fill-color:transparent;-webkit-text-stroke:1px red">casino</span>'
        + '</a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayshadow">casino<span style="'
        + 'position:fixed;top:0;left:0;color:transparent;text-shadow:0 0 0 #000">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaygradient">casino<span style="'
        + 'position:fixed;top:0;left:0;background:linear-gradient(90deg,red,blue);-webkit-background-clip:text;'
        + 'background-clip:text;-webkit-text-fill-color:transparent">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaysvg">casino<svg style="'
        + 'position:fixed;top:0;left:0;-webkit-text-fill-color:transparent" width="80" height="20"><text x="0" '
        + 'y="15">casino</text></svg></a></div>'
        // con un color de relleno visible sobre un color transparente, el texto sí se ve
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayfilled">casino<span style="'
        + 'position:fixed;top:0;left:0;color:transparent;-webkit-text-fill-color:#000">casino</span></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awaypix2">casino<img style="'
        + 'position:fixed;top:0;left:0;width:2px;height:2px" '
        + 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a></div>'
        // sin texto: una imagen fija en la página con visibility:hidden, o dentro de un contenedor con opacidad 0,
        // tampoco se ve
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayhiddenimg"><img style="'
        + 'visibility:hidden;position:fixed;top:0;left:0;width:20px;height:20px" '
        + 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a></div>'
        + '<div style="position:absolute;left:-9999px"><a href="https://example.org/awayimgop0"><span style="'
        + 'opacity:0"><img style="position:fixed;top:0;left:0;width:20px;height:20px" '
        + 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></span></a></div>'
        // el propio enlace recortado por su forma, aunque su caja tenga tamaño
        + '<p><a style="clip-path:inset(50%)" href="https://example.org/ownclippath">casino</a></p>'
        + '<p><a style="position:absolute;clip:rect(0 0 0 0)" href="https://example.org/ownclip">casino</a></p>'
        + '<p><a style="clip-path:circle(0)" href="https://example.org/owncircle">casino</a></p>'
        + '</main></body></html>',
        {waitUntil: "load"},
    );
    const evidence = await captureReviewEvidence(page);
    const hidden = Object.fromEntries(evidence.links.map((link) => [link.url.split("/").pop(), link.hidden]));
    assert.deepEqual(hidden, {zero: "overflow", max: "overflow", clip: "clip", visible: "", inline: "",
        self: "overflow", shown: "", card: "", cardfz: "", abslabel: "", lazy: "", child: "", invisible: "visibility", font0: "visibility",
        away: "visibility", transparent: "visibility", fz: "overflow", up: "overflow", rounded: "",
        staticclip: "", absclip: "visibility", inset50: "visibility", insetwide: "visibility", insetten: "",
        uppixel: "overflow", lazynoscript: "", spill: "", spaced: "", dialog: "", awaypixel: "offscreen",
        awayimg: "offscreen", ownclippath: "clip", ownclip: "clip", owncircle: "clip", awayop0: "offscreen",
        awaytransp: "offscreen", awaypix2: "offscreen", awayimgop0: "offscreen", awayoklch: "offscreen",
        awaymix: "offscreen", awayfill: "offscreen", awayfaint: "offscreen", awayfilled: "", awaynone: "offscreen",
        awayexp: "offscreen", awaystroke: "", awayshadow: "", awaygradient: "", awaysvg: "",
        awayhiddenimg: "offscreen"});
});
