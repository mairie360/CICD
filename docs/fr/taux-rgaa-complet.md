# Taux RGAA complet (MAIR-1374)

Version anglaise : section « RGAA complete rate » du [`README.md`](../../README.md).

Depuis MAIR-1374, la porte RGAA compte **tous les critères applicables** (les 62 des deux fronts), et
plus seulement ceux que les contrôles automatiques décident.

## Partie déterministe

Un critère dont la grille est mécanique a `coverage: full` dans `tests/a11y/criteria.yaml` : ses
contrôles le décident (18 critères sur 106 ; 5.4, 5.7, 10.11 et 13.8 les ont rejoints avec les
scénarios `header-association` et `moving-content` et un `table-title` renforcé ; `moving-content` laisse de côté les indicateurs de chargement et met en revue une animation qui s'arrête avec le réglage système « réduire les animations »). Chaque autre
critère porte un champ `why` (ce que les contrôles ne peuvent pas décider, et pourquoi) et un mode
`ai`.

## Partie IA

Chaque critère non décidé par les contrôles reçoit un verdict IA avec son explication :

- les types d'éléments de MAIR-320 (1.3, 6.1, 11.2, 11.9, 13.5, 13.6, 3.1, 7.4, 9.1, 11.3) ;
- `ai: review`, la **revue de page**, pour tous les autres : une requête par page juge tous les
  critères restants de la page, avec son titre, son arbre d'accessibilité (snapshot ARIA), une
  capture, de courts inventaires (champs et leur `autocomplete`, liens vers des documents, cadres,
  médias, tableaux, changements de langue) et, pour chaque critère, sa question (`ask` dans
  `criteria.yaml`) et les éléments que les contrôles ont laissés à revoir sur la page. Réponses :
  `valid`, `invalid` (en nommant l'élément fautif), `uncertain`, ou `not_applicable` quand la page
  n'a rien de ce dont parle le critère. Un critère `full` dont les contrôles ont laissé des éléments
  à revoir (« incomplete » d'axe) est jugé de la même façon sur ces éléments.

Les verdicts sont indexés par l'empreinte de l'élément ou de la page. Seuls les éléments nouveaux ou
modifiés sont jugés, plus ceux trouvés `invalid` à un autre commit (`RGAA_REVISION`, le commit
testé). Un run sur le même commit ne fait aucun appel au modèle : tout vient du cache.

## Statut final et taux

Un contrôle en échec invalide le critère. Sinon les contrôles le valident (couverture complète,
rien à revoir), ou l'IA décide : un élément ou une page `invalid` l'invalide, tout `valid` le
valide, `uncertain` le laisse **non approuvé**, tout `not_applicable` le rend non applicable. Sans
verdict IA (pas de clé, échec de l'IA), un critère n'est pas approuvé.

**Taux complet** = validés ÷ (validés + invalidés + non approuvés), arrondi à la décimale
inférieure. C'est la porte des fronts (job `rgaa` de `promote-prod.yml`) et de `lib-components`.
`RGAA_RATE=ci` revient au taux CI (validés ÷ décidés) ; `promote-prod` ne le fait que pour un dry run
sans clé IA. Le rapport (`report.json` version 2) sépare la partie déterministe et la partie IA, et
liste chaque échec IA avec son explication.

## Avant chaque release dev

`frontend-cicd.yml` lance le moteur à chaque push sur `main`, dans le job `accessibility_dev`, avant
`release-dev`, avec le même cache de verdicts que la porte prod. Entrée `rgaa_dev_gate` : `report`
(par défaut : rapport et alerte n8n, la release continue), `enforce` (un échec bloque `release-dev`,
une fois les deux fronts au-dessus du seuil) ou `off`.

## Bibliothèque

`lib-components` est la base des deux fronts : sa porte est à `rgaa_min_rate: 100`, et avec
`rgaa_require_components: true` le job échoue aussi quand un composant exporté n'est montré par
aucune story de son `rgaa.yaml`. Les composants sans élément propre sont listés sous
`components.without_element`. La porte des fronts reste en place : elle seule voit l'assemblage réel.
