import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

// Zero-LLM anti-scam & anti-spam guard bot for Expressive Group Chat.
// Deploy (and set the secrets) with ./setup.sh; later code changes deploy with `npm run deploy`.
export default defineConfig({
	worker: {
		name: "expressiveos-guard-bot",
		compatibilityDate: "2026-10-06",
		compatibilityFlags: ["nodejs_compat"],
		entrypoint,
		workersDev: true,
		observability: { enabled: true, traces: { enabled: true } },
		env: {
			// Small JSON records only: seen update_ids, caches, allowlist overrides, recent actions.
			// R2 rather than KV because a record must be readable the moment it's written.
			STATE: bindings.r2({ name: "expressiveos-guard-bot" }),
			CHAT_ID: bindings.text("-1004427242312"),
			LOG_CHAT_ID: bindings.text(""),
			ALLOW_HOSTS: bindings.text(
				"github.com,raw.githubusercontent.com,gist.github.com,xdaforums.com,forum.xda-developers.com,sourceforge.net,pastebin.com,paste.rs,dpaste.com,del.dog,hastebin.com,termbin.com,ghostbin.com,gitlab.com,expressiveos.org,daryldenson-apps.workers.dev",
			),
			ALLOW_TG_HANDLES: bindings.text("expressivegroup,expressivelauncherfeedback"),
			ALLOW_CHANNEL_IDS: bindings.text("-1004337009139"),
			ALLOW_BOT_IDS: bindings.text(""),
			MIN_BAN_SCORE: bindings.text("100"),
			ALERT_SCORE: bindings.text("60"),
			CAS_MODE: bindings.text("alert"),
			DRY_RUN: bindings.text("false"),
			TELEGRAM_BOT_TOKEN: bindings.secret(),
			TELEGRAM_WEBHOOK_SECRET: bindings.secret(),
		},
	},
});
