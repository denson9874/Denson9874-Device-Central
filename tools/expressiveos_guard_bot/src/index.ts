// ExpressiveOS Guard Bot Worker:
//   GET  /          banner
//   GET  /health    live bot status & rights check (no secrets)
//   POST /telegram  Telegram webhook (checked against TELEGRAM_WEBHOOK_SECRET)

import { Telegram } from "./clients.ts";
import { type BotEnv, type GuardConfig, getJSON } from "./env.ts";
import {
	handleTelegram,
	parseCasMode,
	parseOptionalChatId,
	redactSecrets,
	resolveMode,
} from "./telegram.ts";

export default {
	async fetch(request: Request, env: BotEnv): Promise<Response> {
		const { pathname } = new URL(request.url);
		if (request.method === "GET" && pathname === "/") {
			return new Response("ExpressiveOS guard bot\n");
		}
		if (request.method === "GET" && pathname === "/health") {
			try {
				const tg = new Telegram(env.TELEGRAM_BOT_TOKEN);
				const config = (await getJSON<GuardConfig>(env.STATE, "config.json")) ?? null;
				const parsedBotId = Number(env.TELEGRAM_BOT_TOKEN.split(":")[0]);
				const hasBotId = Number.isSafeInteger(parsedBotId) && parsedBotId > 0;
				const [me, member] = hasBotId
					? await Promise.all([
							tg.call<{ id?: number; username?: string }>("getMe", {}),
							tg.getChatMember(Number(env.CHAT_ID), parsedBotId),
						])
					: await (async () => {
							const info = await tg.call<{ id: number; username?: string }>("getMe", {});
							const chatMember = await tg.getChatMember(Number(env.CHAT_ID), info.id);
							return [info, chatMember] as const;
						})();
				const isCreator = member.status === "creator";
				return Response.json({
					ok: true,
					bot: me.username ? `@${me.username}` : null,
					status: member.status ?? null,
					can_restrict_members: isCreator || Boolean(member.can_restrict_members),
					can_delete_messages: isCreator || Boolean(member.can_delete_messages),
					log_chat_configured: parseOptionalChatId(env.LOG_CHAT_ID) !== null,
					mode: resolveMode(config, env),
					cas_mode: parseCasMode(env.CAS_MODE),
				});
			} catch (err) {
				const message = redactSecrets(err instanceof Error ? err.message : String(err), env);
				console.error(JSON.stringify({ event: "health_error", error: message }));
				return Response.json({ ok: false, error: "health_check_failed" }, { status: 502 });
			}
		}
		if (request.method === "POST" && pathname === "/telegram") {
			return handleTelegram(request, env);
		}
		return new Response("Not Found", { status: 404 });
	},
};
