/* Test artifact of the design-match engine: one screen, four frames. */
window.M360_MAQUETTE = {
  schema: 1,
  version: '2026-12-14',
  width: 800,
  height: 600,
  clock: '2026-12-07T10:00:00',
  settle: 100,
  busy: '[aria-busy="true"]',
  hide: ['.sim'],
  screens: [{ key: 'accueil', title: 'Accueil', file: 'accueil.html', route: '/', content: 'main', grow: true }],
  frames: [
    { id: 'accueil/liste/chargé/clair', title: 'Liste', steps: [] },
    { id: 'accueil/liste/erreur/clair', title: 'Erreur', steps: [{ click: '.sim [data-v=error]', any: true }, { wait: 50 }] },
    { id: 'accueil/liste/chargement/clair', title: 'Chargement', hold: true, steps: [{ js: "document.querySelector('main').innerHTML = '<p>Chargement des projets</p>'" }] },
    { id: 'accueil/liste/cassée/clair', title: 'Étape introuvable', steps: [{ click: '#absent' }] },
  ],
};
