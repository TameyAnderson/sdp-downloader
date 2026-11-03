# Mini App — React / Material 3

The root `index.html` loads the production IIFE bundle at `/assets/material.js`.
The same build works from `file://` using `./static/material.js`, without a server.
There is no Node.js runtime in the production bot container.

## Local development

Use Node.js 22.12+:

```sh
npm ci
npm run build
npm run dev
```

Open `http://127.0.0.1:5173/`. Without Telegram this is a read-only design preview.
For explicitly labelled sample data, run `npm run demo:prepare` then open
`http://127.0.0.1:5173/?demo=admin` (also `user` and `error`). MSW intercepts all
`/api/*` requests in this development-only mode. No real media is downloaded.
The demo code, identity and service worker are excluded from the production build.

## Structure

- `main.tsx`: adaptive navigation, Telegram integration, themes and local preferences.
- `Home.tsx`: persistent draft, download form and metadata preview (admin API only).
- `Jobs.tsx`: live tasks, paginated history, filtering, cancellation and safe retry.
- `Settings.tsx`: administrator settings, cookies, services, access and statistics.
- `api.ts`: authentication, request timeouts, Zod validation and OpenAPI types.
- `tokens.css`, `style.css`: paired Material 3 roles and responsive layouts.
- `i18n.ts`: preserved Ukrainian/English labels; new components use bilingual text helpers.

React renders text safely; raw API HTML is never inserted. History URLs only allow
HTTP(S). Telegram initData is sent in the existing header/body, never persisted.
Role-based visibility is not authorization: the server still checks each operation.

The progress indicator is a native <progress> styled with M3 tokens (Material Web was dropped); all React controls use semantic
HTML with shared M3 tokens; this is not a Jetpack Compose or full Expressive port.
Motion supplies navigation/entry transitions and honors reduced-motion preferences.

## Verification

```sh
npm run build
npm run test:unit
npm run test:ui
npm run api:types
```

Unit tests use Vitest, React Testing Library and MSW. Browser tests use Playwright
and axe-core against isolated API fixtures. Set `PLAYWRIGHT_CHANNEL=msedge` when
using installed Edge, or install Playwright Chromium. Set `MINIAPP_SCREENSHOT_DIR`
to save visual evidence. Tests do not exercise real Telegram delivery or redeploy.

Current API limitations: history jobs do not expose thumbnail IDs or Telegram
message links, so entries use source icons and original links. Source title,
duration and size are shown when returned by the preview API. Existing server
permissions keep that preview endpoint administrator-only.

The pre-redesign HTML is retained locally in `backups/before-design-20260919/`.
