/* Test front of the design-match engine: the same screen as the test artifact, with one deliberate gap (the
 * pill text is 13 px instead of 14 px), a scenario endpoint like the simulated servers of the fronts, and a
 * session cookie minted at `/__design-match/cookies` without which the page asks to sign in (plan `cookiesUrl`). */
import { createServer } from 'node:http';

let scenario = 'default';
const SESSION = 'session=fixture-session';
const page = signedIn => (!signedIn ? '<!doctype html><html lang="fr"><body><p>Connexion requise</p></body></html>' : `<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Accueil</title>
<style>
:root{--mairie-accent:#2d786c;--mairie-danger:rgb(158, 16, 38);--mairie-border:#d7e0de}
body{margin:0;font:16px/1.5 sans-serif;color:#383f51;background:#f1f6f5}
main{padding:24px}
h1{font-size:26px;font-weight:650;margin:0 0 16px}
.card{background:#fff;border-radius:12px;padding:16px;margin-bottom:12px}
.pill{display:inline-block;font-size:13px;font-weight:500;padding:2px 8px;border-radius:999px;background:#eef8f6;color:#2d786c}
</style></head>
<body><main><h1>Projets</h1><div id="list">${scenario === 'error'
    ? '<p role=alert>Service indisponible</p>'
    : '<div class="card"><strong>Rénovation de la mairie</strong> <span class="pill">En cours</span></div><div class="card"><strong>Parc des Tilleuls</strong> <span class="pill">À faire</span></div>'}</div></main></body></html>`);

export function startFront() {
  const server = createServer((request, response) => {
    if (request.method === 'POST' && request.url === '/__design-match/scenario') {
      let body = '';
      request.on('data', chunk => { body += chunk; });
      request.on('end', () => { scenario = JSON.parse(body).scenario; response.writeHead(204); response.end(); });
      return;
    }
    if (request.method === 'GET' && request.url === '/__design-match/cookies') {
      response.writeHead(200, { 'content-type': 'application/json' });
      response.end(JSON.stringify([{ name: 'session', value: 'fixture-session' }]));
      return;
    }
    response.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    if (scenario === 'loading') {
      // Streamed like a Next route: the loading screen first, then the error of a read given up.
      response.write('<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>Accueil</title><style>body{margin:0;font:16px/1.5 sans-serif;color:#383f51;background:#f1f6f5}main{padding:24px}</style></head><body><main id="app"><p>Chargement des projets</p></main>');
      setTimeout(() => response.end('<script>document.getElementById("app").innerHTML="<p role=alert>Service indisponible</p>"</script></body></html>'), 4000);
      return;
    }
    response.end(page((request.headers.cookie ?? '').split(/;\s*/).includes(SESSION)));
  });
  return new Promise(ok => server.listen(0, '127.0.0.1', () => ok({ url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise(done => server.close(done)) })));
}
