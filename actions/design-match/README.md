# Design match: a front against the frames of its artifact (MAIR-1390, epic MAIR-1386)

Each screen artifact of Mairie360 (« Front unique Mairie360 », « Login Mairie360 »…) declares mockup
frames: one fixed-size image per screen and state. This action renders the same states on the front of the
run and compares them, so that a rendering gap is seen by the CI before the merge instead of by a manual
`/design-match` long after.

## What it does

1. Installs and builds the front (production build: `next dev` stops on its update notice), optionally with a
   packed `@mairie360/lib-components` installed over its pinned version (`lib_tarball`, lib variant).
2. Starts the front and its simulated server (commands of the plan), waits for `ready`.
3. In the pinned Playwright image (`runner-image`, the RGAA engine's), for every frame of the artifact:
   - serves the versioned copy of the artifact and opens the frame's page with `window.name =
     m360-frame:<id>`: the artifact's own `maquette/driver.js` replays the frame, grows the viewport and
     reports the region to capture;
   - opens the front's route in the state the plan gives (scenario of the simulated server, cookies, steps)
     with the artifact's viewport, clock, time zone and locale, motion off, fonts loaded; `page-runtime.js`
     settles it like the driver (busy regions gone, DOM quiet) and grows page-like screens the same way;
   - compares the pixels (`pixelmatch`, no scaling: another size is a difference) and the texts (computed
     family, size, weight, line height, colour, letter spacing of every text found on both sides; texts found
     on one side only), per lib component (`data-m360-component`), and the `--mairie-*` variables.
4. Writes the job summary (one line per frame: pixel gap, texts in gap, texts of one side only, status;
   the artifact version compared), uploads `artifact.png`, `front.png`, `diff.png`, `side-by-side.png` and
   `measures.json` per frame (artifact `design-match`), and decides:
   - `informative`: never fails (the mode until MAIR-1376 aligns the fronts);
   - `blocking`: fails when a frame is over `max_pixel_ratio` or `max_text_mismatches`, when a frame of the
     artifact is in error (an artifact must replay without error before it is validated), or when the front
     cannot be put in a planned state.

Two runs on the same commit give the same result: same image (browser and fonts), frozen clock
(`page.clock.setFixedTime` with the artifact's `clock`), `Europe/Paris`, `fr-FR`, reduced motion, no caret,
no scrollbar, frames captured one at a time. The end-to-end test (`tests/run.e2e.test.mjs`) checks it.

## Using it

A front (`frontend-cicd.yml`):

```yaml
    uses: mairie360/CICD/.github/workflows/frontend-cicd.yml@<release>
    with:
      design_match_plan: design-match/design-match.json
      design_match_mode: informative        # blocking once MAIR-1376 is done
```

The lib (`front-libs-cicd.yml`): `design_match_front: mairie360/Mairie360_Web_Service` builds the lib of the
run, packs it, installs it in the front and runs the same comparison (the front's plan); the lib's
repository must be allowed to read the front's private packages (package settings, « Manage Actions access »).

### The plan (in the front's repository)

```json
{
  "schema": 1,
  "artifact": "artifact",
  "artifactName": "Front unique Mairie360",
  "server": {
    "install": "npm ci",
    "build": "npm run build",
    "start": "node design-match/start.mjs",
    "ready": "http://127.0.0.1:5000/api/design-match/ready"
  },
  "baseUrl": "http://127.0.0.1:5000",
  "scenarioUrl": "http://127.0.0.1:4010/__design-match/scenario",
  "cookiesUrl": "http://127.0.0.1:4010/__design-match/cookies",
  "busy": "[aria-busy=\"true\"], .mairie-skeleton",
  "hide": [],
  "frames": {
    "projets/liste/chargé/clair": {},
    "projets/liste-tableau/chargé/clair": { "steps": [{ "click": "[role=radio]", "text": "Tableau" }] },
    "projets/liste/chargement/clair": { "scenario": "loading", "hold": true },
    "tableau-de-bord/cadre/notifications/clair": { "skip": "Pas de notification servie par le BFF" }
  }
}
```

- `artifact`: folder of the artifact copy, relative to the plan (it holds `maquette/frames.js`).
- `scenarioUrl`: the simulated server receives `POST {"scenario": "<name>"}` before each frame (`default` when
  the frame names none) and serves that scenario until the next one.
- A frame: `route` (default: the screen's `route`), `scenario`, `steps` (grammar of `maquette/driver.js`:
  `click {click, text?, nth?, any?}`, `fill {fill, value}`, `key {key?, press}`, `js`, `wait`, `until`,
  `loaded`, `blur`), `content` (region of a content-only frame, default the screen's `content`), `hold`
  (loading state: shot as soon as the content shows, while the document is still streamed), or `skip` with the reason the front cannot show it.
  A frame of the artifact absent from the plan is listed as « absente du plan ».
- `cookies` (`[{ "name", "value", "path"?, "secure"? }]`) are set before each frame; `cookiesUrl` adds the cookies the
  simulated server answers at that URL (same shape), read once before the first frame: a session token the
  front's guard reads (a JWT with its expiry) is minted at run time, never written in the repository.
  `secure` is kept, and always set for a `__Host-` / `__Secure-` name (a production front's
  `__Host-accessToken`): Chromium refuses such a cookie without it, and still sends it to `http://127.0.0.1`.
- `${NAME}` in a cookie value, `scenarioUrl` or `cookiesUrl` is read from the environment of the engine.
- `inject: true`: for an artifact whose pages do not load the frame mode yet (« Login Mairie360 »), the engine
  serves each page of the copy with `maquette/frames.js` and `maquette/driver.js` right after `<body>`. The copied pages stay the artifact's files; the front's
  repository writes the artifact's `maquette/frames.js`, which the artifact adopts at its next validation.

## Contract of an artifact (schema 1)

`maquette/frames.js` defines `window.M360_MAQUETTE`:

| Field | |
| --- | --- |
| `schema` | `1`; a schema the engine does not know is refused (exit 2). Missing: read as 1, with a warning |
| `version` | number or date of the artifact version, written in the summary. Missing: a warning |
| `width`, `height` | base viewport (px) |
| `clock` | frozen date of the frames |
| `settle`, `busy`, `hide` | wait before replaying, selector of the loading regions, simulation controls to hide |
| `screens[]` | `key`, `file`, `route` (route of the front), `content` (region of content-only frames), `grow` (page-like: the viewport grows to show it whole) |
| `frames[]` | `id` = `<screen>/<view>/<state>/<theme>`, `title`, `shell` (keep the shell), `viewport` (overlay: keep the base viewport), `hold`, `content`, `steps` |

`maquette/driver.js` (reference copy: `reference/driver.js`, with the gallery `reference/maquette.html`) is
loaded by every page of the artifact. The engine serves its reference copy when the front's copy of the
artifact has none: a front leaves the driver out of its copy, so that its own security scan (Semgrep refuses
the driver's `postMessage(…, '*')` to the engine's page) does not scan the engine's code. When `window.name` is `m360-frame:<id>` it freezes the clock and the
motion, hides the simulation controls, replays the frame, sets `data-m360-frame-ready` (or
`data-m360-frame-error`) on `<html>` and posts `{ state: 'resize', height }` then `{ state: 'ready' | 'error',
errors, viewport, clip }`. Rules for the artifact:

- no frame in error: a step that finds nothing puts the frame in error, and the blocking mode fails;
- frame ids are stable: renaming one breaks the plans that map it;
- no external resource needed to render besides the lib's stylesheet and the font;
- the artifact's files are copied into the front's repository (`artifact/`) at each validation of the
  artifact (see « Source of the reference frames »).

## Decisions taken (the « à trancher » of MAIR-1390)

- **Source of the reference frames**: a versioned copy of the artifact's files in the front's repository.
  The artifacts are private to their owner on claude.ai (the link fails for everyone else), so the CI cannot
  download them; the copy also makes a comparison reproducible and reviewable. The engine captures the
  artifact itself from that copy (no reference PNG committed).
- **Thresholds**: both, per frame: share of differing pixels (`max_pixel_ratio`, default 2 %) and number of
  texts whose computed style differs (`max_text_mismatches`, default 0). Values to set when the job turns
  blocking, after MAIR-1376.
- **Cost**: the job runs on every event of the front, in parallel with the other checks; it only needs the
  install. `frames` restricts a run to some frames (local iterations).
- **Next's update notice**: avoided by the production build (`npm run build` then the front's server).
