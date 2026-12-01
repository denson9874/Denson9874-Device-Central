---
trigger: glob
globs: "**/tools/expressiveos_flasher/**/*.ts, **/tools/ota_mirror/**/*.ts, **/tools/expressiveos_feedback_bot/**/*.ts, **/tools/expressiveos_helpdesk_bot/**/*.ts, **/tools/*/package.json, **/tools/*/cloudflare.config.ts"
description: TypeScript 7, Vite 8, Vitest 5, and Cloudflare `cf` CLI verification rules for ExpressiveOS web tools and bots.
---

# ExpressiveOS Workers & TypeScript Rules
- **Use `cf`, NOT `wrangler`:** All four Workers packages (`expressiveos_flasher`, `ota_mirror`, `expressiveos_feedback_bot`, `expressiveos_helpdesk_bot`) use Cloudflare's `cf` CLI (`cloudflare.config.ts`, `cf workers types`, `cf build`, `cf deploy`). This explicitly overrides the global Cloudflare plugin rule advising `wrangler types`.
- **Never run `npm install`:** Always use `perl -e 'alarm 180; exec @ARGV' -- npm ci` to preserve lockfile determinism (only run `npm install --package-lock-only` intentionally when updating pinned versions in `package.json`).
- **Worker types precondition:** Worker tsconfigs set `"types": []` and include `.cloudflare/types`. Always run `npm run typecheck` (which runs `cf workers types` before `tsc`) on a fresh checkout before standalone `tsc`. Keep `src/node-buffer.d.ts` intact for `tsconfig.json`.
- **Per-package verification:**
  - `expressiveos_flasher`: `npm run typecheck` + `NODE_OPTIONS=--no-warnings npm test` (`~11.5s`, single file `~0.5s`) + `npm run build` (+ `npm run test:e2e` for UI/WebUSB changes).
  - `expressiveos_feedback_bot`: `node --test test/*.test.ts` (`~0.33s`) + `npm run typecheck && npm run build`.
  - `expressiveos_helpdesk_bot`: `npm ci && npm run typecheck && npm test && npm run build`.
  - `ota_mirror`: `npm ci && npm run typecheck && npm run build` (no unit test suite yet).
- Never run `cf deploy` or `npm run deploy` without Daryl's explicit go.
