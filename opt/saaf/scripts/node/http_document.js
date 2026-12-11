// URL del documento que sirvió el servidor: la primera respuesta de documento del marco principal que no es
// una redirección HTTP, antes de cualquier navegación por JS o meta refresh.
//
// No sirve response.url() de page.goto: si un <script> redirige antes de domcontentloaded, goto devuelve la
// respuesta del destino y la redirección por JS parecería un 301. scraper.js informa esta respuesta en
// http_url y http_status: el historial de las mejoras sabe así qué página respondió 404/410 y cuál se cargó.
//
// Registrar antes de page.goto. Devuelve una función que da {url, status} de esa respuesta, o null si aún no
// hubo ninguna. status es el de ese documento: el de page.goto puede ser el del destino de un script temprano.
export function trackHttpDocument(page) {
    let served = null;
    page.on("response", resp => {
        const req = resp.request();
        if (served || !req.isNavigationRequest() || req.frame() !== page.mainFrame()) return;
        if (resp.status() >= 300 && resp.status() < 400) return;
        served = {url: resp.url(), status: resp.status()};
    });
    return () => served;
}
