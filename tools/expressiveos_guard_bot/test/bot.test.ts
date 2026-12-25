import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { ActionRecord, AdminCache, BotEnv, CasCache, GuardConfig } from "../src/env.ts";
import { getJSON, putJSON } from "../src/env.ts";
import worker from "../src/index.ts";
import { handleTelegram } from "../src/telegram.ts";
import { ADMIN_ID, CHAT, LOG_CHAT, World, post } from "./world.ts";

const SCREENSHOT_SCAM =
	"The chat \u201CExpressive Group Chat\u201D is transitioning to a new group.\nPress the \u201CLaunch\u201D button below to join the new chat. \uD83D\uDC47";

function withWorld(
	fn: (world: World) => Promise<void>,
	overrides: Partial<BotEnv> = {},
): () => Promise<void> {
	return async () => {
		const world = new World(overrides);
		try {
			await fn(world);
		} finally {
			world.restore();
		}
	};
}

function dm(userId: number, text: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
	return {
		message: {
			message_id: 5000 + Math.floor(Math.random() * 1000),
			date: Math.floor(Date.UTC(2026, 11, 25, 17, 30) / 1000),
			chat: { id: userId, type: "private", first_name: "User" },
			from: { id: userId, first_name: userId === ADMIN_ID ? "Daryl" : "Random", username: userId === ADMIN_ID ? "denson9874" : "random" },
			text,
			...extra,
		},
	};
}

function callbackQuery(
	data: string,
	fromId: number,
	opts: { chatId?: number; messageId?: number; text?: string; id?: string } = {},
): Record<string, unknown> {
	return {
		callback_query: {
			id: opts.id ?? "cb-1",
			from: { id: fromId, first_name: fromId === ADMIN_ID ? "Daryl" : "Member", username: fromId === ADMIN_ID ? "denson9874" : "member" },
			message: {
				message_id: opts.messageId ?? 8001,
				date: Math.floor(Date.UTC(2026, 11, 25, 17, 15) / 1000),
				chat: { id: opts.chatId ?? LOG_CHAT, type: "supergroup", title: "Guard Logs" },
				text: opts.text ?? "Evidence card body",
			},
			data,
		},
	};
}

function chatMemberJoin(userId: number, opts: { date?: number; oldStatus?: string; newStatus?: string; isBot?: boolean } = {}): Record<string, unknown> {
	return {
		chat_member: {
			chat: { id: CHAT, type: "supergroup", title: "Expressive Group Chat" },
			from: { id: userId, is_bot: opts.isBot ?? false, first_name: "Joiner", username: `u${userId}` },
			date: opts.date ?? Math.floor(Date.UTC(2026, 11, 25, 17, 10) / 1000),
			old_chat_member: {
				status: opts.oldStatus ?? "left",
				user: { id: userId, is_bot: opts.isBot ?? false, first_name: "Joiner", username: `u${userId}` },
			},
			new_chat_member: {
				status: opts.newStatus ?? "member",
				user: { id: userId, is_bot: opts.isBot ?? false, first_name: "Joiner", username: `u${userId}` },
			},
		},
	};
}

describe("HTTP endpoints and auth", () => {
	it("GET / returns 200 ExpressiveOS guard bot banner", withWorld(async (world) => {
		const res = await worker.fetch(new Request("https://bot.example/"), world.env);
		assert.equal(res.status, 200);
		assert.equal(await res.text(), "ExpressiveOS guard bot\n");
	}));

	it("GET /health returns live metadata without leaking secrets", withWorld(async (world) => {
		const res = await worker.fetch(new Request("https://bot.example/health"), world.env);
		assert.equal(res.status, 200);
		const raw = await res.text();
		assert.equal(raw.includes(world.env.TELEGRAM_BOT_TOKEN), false);
		assert.equal(raw.includes(world.env.TELEGRAM_WEBHOOK_SECRET), false);
		const body = JSON.parse(raw) as Record<string, unknown>;
		assert.equal(body.ok, true);
		assert.equal(body.bot, "@expressive_guard_bot");
		assert.equal(body.status, "administrator");
		assert.equal(body.can_restrict_members, true);
		assert.equal(body.can_delete_messages, true);
		assert.equal(body.log_chat_configured, true);
		assert.equal(body.mode, "live");
		assert.equal(body.cas_mode, "alert");
	}));

	it("POST /telegram rejects missing or wrong secret with 401 and invalid JSON with 400", withWorld(async (world) => {
		const missing = await worker.fetch(
			new Request("https://bot.example/telegram", { method: "POST", body: JSON.stringify({ update_id: 1 }) }),
			world.env,
		);
		assert.equal(missing.status, 401);

		const wrong = await world.send({ message: post(999, { text: "hi" }) }, "wrong-secret", 2);
		assert.equal(wrong.status, 401);

		const badJson = await handleTelegram(
			new Request("https://bot.example/telegram", {
				method: "POST",
				headers: { "X-Telegram-Bot-Api-Secret-Token": "tg-secret" },
				body: "{not json",
			}),
			world.env,
		);
		assert.equal(badJson.status, 400);
	}));
});

describe("enforcement, edited messages, sender_chat, and error handling", () => {
	it("deletes, bans+purges, records recent-actions.json, and posts evidence card for screenshot scam in Off-topic", withWorld(async (world) => {
		const msg = post(999, { from: { id: 4242, first_name: "Scammer", username: "scam_acct" }, text: SCREENSHOT_SCAM });
		const res = await world.send({ message: msg }, "tg-secret", 10);
		assert.equal(res.status, 200);

		const deletes = world.tgCalls("deleteMessage");
		assert.equal(deletes.length, 1);
		assert.deepEqual(deletes[0].body, { chat_id: CHAT, message_id: msg.message_id });

		const bans = world.tgCalls("banChatMember");
		assert.equal(bans.length, 1);
		assert.deepEqual(bans[0].body, { chat_id: CHAT, user_id: 4242, revoke_messages: true });

		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.ok(actions && actions.length === 1);
		assert.equal(actions[0].kind, "ban");
		assert.equal(actions[0].userId, 4242);
		assert.equal(actions[0].topic, 999);
		assert.equal(actions[0].edited, false);
		assert.ok(actions[0].rules.includes("R1"));
		assert.equal(actions[0].id, `ban:${CHAT}:${msg.message_id}:false`);

		const logs = world.tgCalls("sendMessage").filter((c) => c.body.chat_id === LOG_CHAT);
		assert.equal(logs.length, 1);
		assert.match(logs[0].body.text, /ET/);
		assert.ok(logs[0].body.text.includes("R1"));
		const buttons = logs[0].body.reply_markup.inline_keyboard.flat() as Array<{ callback_data: string }>;
		assert.ok(buttons.some((b) => b.callback_data === "ga:4242"));
		assert.ok(buttons.some((b) => b.callback_data === "gu:4242"));
	}));

	it("catches edited_message bypass on text (different update_id, same message_id) and marks edited: true", withWorld(async (world) => {
		const initial = post(999, { from: { id: 5151, first_name: "Sneaky" }, text: "hi" });
		assert.equal((await world.send({ message: initial }, "tg-secret", 20)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);

		const edited = { ...initial, text: SCREENSHOT_SCAM };
		assert.equal((await world.send({ edited_message: edited }, "tg-secret", 21)).status, 200);
		assert.equal(world.tgCalls("deleteMessage").length, 1);
		assert.deepEqual(world.tgCalls("banChatMember")[0].body, { chat_id: CHAT, user_id: 5151, revoke_messages: true });

		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.[0].edited, true);
		assert.equal(actions?.[0].id, `ban:${CHAT}:${initial.message_id}:true`);
		const logText = world.tgCalls("sendMessage").find((c) => c.body.chat_id === LOG_CHAT)?.body.text ?? "";
		assert.match(logText, /edited:\s*yes/i);
	}));

	it("Review Focus #5: catches edited_message photo caption changed to scam caption", withWorld(async (world) => {
		const initial = post(999, {
			from: { id: 5252, first_name: "CapSpam" },
			photo: [{ file_id: "p1", width: 100, height: 100 }],
			caption: "nice",
		});
		assert.equal((await world.send({ message: initial }, "tg-secret", 30)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);

		const edited = { ...initial, caption: SCREENSHOT_SCAM };
		assert.equal((await world.send({ edited_message: edited }, "tg-secret", 31)).status, 200);
		assert.equal(world.tgCalls("deleteMessage").length, 1);
		assert.deepEqual(world.tgCalls("banChatMember")[0].body, { chat_id: CHAT, user_id: 5252, revoke_messages: true });
		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.[0].edited, true);
	}));

	it("bans external channel scams via banChatSenderChat instead of banChatMember", withWorld(async (world) => {
		const msg = post(999, {
			from: { id: 136817688, is_bot: true, first_name: "Channel" },
			sender_chat: { id: -100999888, type: "channel", title: "Fake News" },
			text: SCREENSHOT_SCAM,
		});
		const res = await world.send({ message: msg }, "tg-secret", 40);
		assert.equal(res.status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		const channelBans = world.tgCalls("banChatSenderChat");
		assert.equal(channelBans.length, 1);
		assert.deepEqual(channelBans[0].body, { chat_id: CHAT, sender_chat_id: -100999888 });
		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.[0].senderChatId, -100999888);
	}));

	it("Review Focus #2: keeps stale admin cache on 500 after TTL, and skips ban on cold start 500", withWorld(async (world) => {
		// Prime cache with a normal message, then expire fetchedAt past 10m TTL.
		assert.equal((await world.send({ message: post(999, { text: "hello" }) }, "tg-secret", 50)).status, 200);
		const cached = await getJSON<AdminCache>(world.bucket, "admin-cache.json");
		assert.ok(cached);
		await putJSON(world.bucket, "admin-cache.json", { ...cached, fetchedAt: 1 });
		world.failAdmins = true;

		// Admin pasting exact scam must remain exempt via stale cache.
		const adminMsg = post(999, { from: { id: ADMIN_ID, first_name: "Daryl", username: "denson9874" }, text: SCREENSHOT_SCAM });
		assert.equal((await world.send({ message: adminMsg }, "tg-secret", 51)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		assert.equal(world.tgCalls("deleteMessage").length, 0);

		// Cold start: zero cache + getChatAdministrators returning 500 must log error and skip ban.
		const cold = new World();
		const errors: string[] = [];
		const origError = console.error;
		console.error = (...args: unknown[]) => {
			errors.push(args.map(String).join(" "));
		};
		try {
			cold.failAdmins = true;
			const res = await cold.send({ message: post(999, { from: { id: 6666, first_name: "Unknown" }, text: SCREENSHOT_SCAM }) }, "tg-secret", 52);
			assert.equal(res.status, 200);
			assert.equal(cold.tgCalls("banChatMember").length, 0);
			assert.equal(cold.tgCalls("deleteMessage").length, 0);
			assert.ok(errors.length > 0, "expected console.error on cold-start admin lookup failure");
		} finally {
			console.error = origError;
			cold.restore();
		}
	}));

	it("final fix #4: does not cache empty [] from getChatAdministrators and preserves stale cache / fails open", withWorld(async (world) => {
		// Prime cache, expire it, return empty [] from getChatAdministrators -> stale cache preserved, admin exempt.
		assert.equal((await world.send({ message: post(999, { text: "hello" }) }, "tg-secret", 53)).status, 200);
		const cached = await getJSON<AdminCache>(world.bucket, "admin-cache.json");
		assert.ok(cached && cached.admins.length > 0);
		const staleTs = 1;
		await putJSON(world.bucket, "admin-cache.json", { ...cached, fetchedAt: staleTs });
		world.admins.clear();

		const errors: string[] = [];
		const origError = console.error;
		console.error = (...args: unknown[]) => {
			errors.push(args.map(String).join(" "));
		};
		try {
			const adminMsg = post(999, { from: { id: ADMIN_ID, first_name: "Daryl", username: "denson9874" }, text: SCREENSHOT_SCAM });
			assert.equal((await world.send({ message: adminMsg }, "tg-secret", 54)).status, 200);
			assert.equal(world.tgCalls("banChatMember").length, 0);
			const afterStale = await getJSON<AdminCache>(world.bucket, "admin-cache.json");
			assert.equal(afterStale?.fetchedAt, staleTs);
			assert.equal(afterStale?.admins.length, cached.admins.length);
			assert.ok(errors.some((e) => e.includes("admin_cache_empty")));
		} finally {
			console.error = origError;
		}

		// Cold start with empty [] must not write admin-cache.json and must skip ban.
		const cold = new World();
		const coldErrors: string[] = [];
		const origColdError = console.error;
		console.error = (...args: unknown[]) => {
			coldErrors.push(args.map(String).join(" "));
		};
		try {
			cold.admins.clear();
			const res = await cold.send({ message: post(999, { from: { id: 6667, first_name: "Unknown" }, text: SCREENSHOT_SCAM }) }, "tg-secret", 55);
			assert.equal(res.status, 200);
			assert.equal(cold.tgCalls("banChatMember").length, 0);
			assert.equal(await getJSON<AdminCache>(cold.bucket, "admin-cache.json"), null);
			assert.ok(coldErrors.some((e) => e.includes("admin_cache_empty")));
		} finally {
			console.error = origColdError;
			cold.restore();
		}
	}));

	it("Review Focus #4: retries cleanly after banChatMember 500 without duplicating recent-actions.json", withWorld(async (world) => {
		const msg = post(999, { from: { id: 7171, first_name: "RetrySpam" }, text: SCREENSHOT_SCAM });
		world.banStatus = 500;
		const first = await world.send({ message: msg }, "tg-secret", 60);
		assert.equal(first.status, 500);
		assert.equal(world.tgCalls("deleteMessage").length, 1);

		// Second delivery succeeds; delete returns 400 (already deleted) and ban succeeds.
		world.deleteStatus = 400;
		world.banStatus = 200;
		const second = await world.send({ message: msg }, "tg-secret", 60);
		assert.equal(second.status, 200);

		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.length, 1);
		assert.equal(actions?.[0].id, `ban:${CHAT}:${msg.message_id}:false`);

		// Third duplicate delivery of same update_id is skipped cleanly.
		const third = await world.send({ message: msg }, "tg-secret", 60);
		assert.equal(third.status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 2);
		assert.equal((await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json"))?.length, 1);
	}));

	it("returns 200 and notes failure in evidence card on Telegram 400/403 delete or ban errors", withWorld(async (world) => {
		world.deleteStatus = 400;
		world.banStatus = 403;
		const msg = post(999, { from: { id: 7272, first_name: "NoRights" }, text: SCREENSHOT_SCAM });
		const res = await world.send({ message: msg }, "tg-secret", 70);
		assert.equal(res.status, 200);
		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.length, 1);
		assert.ok(actions?.[0].note);
		const logText = world.tgCalls("sendMessage").find((c) => c.body.chat_id === LOG_CHAT)?.body.text ?? "";
		assert.match(logText, /delete|rights|403|ban failed/i);
	}));

	it("dedups duplicate delivery of the same update_id and ignores other chat IDs", withWorld(async (world) => {
		const msg = post(999, { from: { id: 7373, first_name: "Dup" }, text: SCREENSHOT_SCAM });
		assert.equal((await world.send({ message: msg }, "tg-secret", 80)).status, 200);
		assert.equal((await world.send({ message: msg }, "tg-secret", 80)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 1);

		const foreign = post(1, { chat: { id: -100111222333, type: "supergroup" }, from: { id: 7474, first_name: "Other" }, text: SCREENSHOT_SCAM });
		assert.equal((await world.send({ message: foreign }, "tg-secret", 81)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 1);
	}));

	it("truncates oversized evidence cards safely to Telegram's 4096-char limit", withWorld(async (world) => {
		const longScam = `${SCREENSHOT_SCAM}\n${"A".repeat(6000)}`;
		const msg = post(999, { from: { id: 7575, first_name: "Long" }, text: longScam });
		assert.equal((await world.send({ message: msg }, "tg-secret", 82)).status, 200);
		const logText = world.tgCalls("sendMessage").find((c) => c.body.chat_id === LOG_CHAT)?.body.text ?? "";
		assert.ok(logText.length > 0 && logText.length <= 4096, `expected <= 4096 chars, got ${logText.length}`);
	}));
});

describe("CAS checks on join and message", () => {
	it("alerts once and dedups repeat join/message alerts for 7 days under casMode=alert", withWorld(async (world) => {
		world.setCasMode("alert");
		world.casListed.add(8001);
		world.casOffenses.set(8001, 2);

		assert.equal((await world.send(chatMemberJoin(8001), "tg-secret", 90)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		assert.equal(world.tgCalls("sendMessage").filter((c) => c.body.chat_id === LOG_CHAT).length, 1);

		// Repeat join and benign message within 7 days must NOT send duplicate alert cards.
		assert.equal((await world.send(chatMemberJoin(8001, { date: Math.floor(Date.UTC(2026, 11, 25, 18, 0) / 1000) }), "tg-secret", 91)).status, 200);
		assert.equal((await world.send({ message: post(999, { from: { id: 8001, first_name: "Joiner" }, text: "hello everyone" }) }, "tg-secret", 92)).status, 200);
		assert.equal(world.tgCalls("sendMessage").filter((c) => c.body.chat_id === LOG_CHAT).length, 1);

		const casCache = await getJSON<CasCache>(world.bucket, "cas:8001");
		assert.equal(casCache?.listed, true);
		assert.ok(typeof casCache?.alertedAt === "number");
	}));

	it("bans CAS-listed user on join AND on first message from existing member under casMode=ban", withWorld(async (world) => {
		world.setCasMode("ban");
		world.casListed.add(8101);
		assert.equal((await world.send(chatMemberJoin(8101), "tg-secret", 100)).status, 200);
		assert.deepEqual(world.tgCalls("banChatMember")[0].body, { chat_id: CHAT, user_id: 8101, revoke_messages: true });

		world.casListed.add(8102);
		const msg = post(999, { from: { id: 8102, first_name: "Existing" }, text: "good morning" });
		assert.equal((await world.send({ message: msg }, "tg-secret", 101)).status, 200);
		assert.deepEqual(world.tgCalls("banChatMember")[1].body, { chat_id: CHAT, user_id: 8102, revoke_messages: true });
	}));

	it("fails open on CAS HTTP 500 and network errors", withWorld(async (world) => {
		world.setCasMode("ban");
		world.casListed.add(8201);
		world.casStatus = 500;
		assert.equal((await world.send(chatMemberJoin(8201), "tg-secret", 110)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);

		world.casStatus = 200;
		world.casThrow = true;
		assert.equal((await world.send(chatMemberJoin(8202), "tg-secret", 111)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
	}));

	it("labels cas_join ban cards as BAN with ga/gu buttons even when MIN_BAN_SCORE > 100", withWorld(async (world) => {
		world.casListed.add(8301);
		assert.equal((await world.send(chatMemberJoin(8301), "tg-secret", 112)).status, 200);
		assert.deepEqual(world.tgCalls("banChatMember")[0].body, { chat_id: CHAT, user_id: 8301, revoke_messages: true });

		const logCall = world.tgCalls("sendMessage").find((c) => c.body.chat_id === LOG_CHAT);
		assert.ok(logCall);
		assert.match(logCall.body.text, /CAS JOIN BAN/);
		const buttons = logCall.body.reply_markup.inline_keyboard.flat() as Array<{ text: string; callback_data: string }>;
		assert.deepEqual(buttons, [
			{ text: "Unban + Allow", callback_data: "ga:8301" },
			{ text: "Unban", callback_data: "gu:8301" },
		]);
	}, { CAS_MODE: "ban", MIN_BAN_SCORE: "150" }));

	it("labels cas_join alert cards as ALERT with gb/gi buttons even when MIN_BAN_SCORE <= 50", withWorld(async (world) => {
		world.casListed.add(8302);
		assert.equal((await world.send(chatMemberJoin(8302), "tg-secret", 113)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);

		const logCall = world.tgCalls("sendMessage").find((c) => c.body.chat_id === LOG_CHAT);
		assert.ok(logCall);
		assert.match(logCall.body.text, /CAS JOIN ALERT/);
		const buttons = logCall.body.reply_markup.inline_keyboard.flat() as Array<{ text: string; callback_data: string }>;
		assert.deepEqual(buttons, [
			{ text: "Ban & Delete", callback_data: "gb:8302:0" },
			{ text: "Ignore", callback_data: "gi:0" },
		]);
	}, { CAS_MODE: "alert", MIN_BAN_SCORE: "40" }));
});

describe("callback_query handling", () => {
	it("rejects non-admins with Admins only alert, ignores wrong chat, and rejects malformed callback_data cleanly", withWorld(async (world) => {
		// Non-admin
		assert.equal((await world.send(callbackQuery("ga:9001", 4242, { id: "cb-nonadmin" }), "tg-secret", 120)).status, 200);
		assert.deepEqual(world.tgCalls("answerCallbackQuery")[0].body, {
			callback_query_id: "cb-nonadmin",
			text: "Admins only",
			show_alert: true,
		});
		assert.equal(world.tgCalls("unbanChatMember").length, 0);

		// Wrong chat ID ignored completely
		assert.equal((await world.send(callbackQuery("ga:9001", ADMIN_ID, { chatId: -100555666777, id: "cb-wrong" }), "tg-secret", 121)).status, 200);
		assert.equal(world.tgCalls("unbanChatMember").length, 0);
		assert.equal(world.tgCalls("answerCallbackQuery").length, 1);

		// Malformed / oversized callback_data rejected cleanly
		for (const bad of ["bogus", "ga:notanumber", `ga:${"1".repeat(70)}`]) {
			const res = await world.send(callbackQuery(bad, ADMIN_ID, { id: `cb-${bad.slice(0, 6)}` }), "tg-secret");
			assert.equal(res.status, 200);
		}
		assert.equal(world.tgCalls("unbanChatMember").length, 0);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		assert.equal(world.tgCalls("answerCallbackQuery").length, 4);
	}));

	it("handles ga (unban+allow), gu (unban only), gb (delete+ban+purge), and gi (ignore) for verified admins", withWorld(async (world) => {
		assert.equal((await world.send(callbackQuery("ga:901", ADMIN_ID, { messageId: 101, id: "cb-ga" }), "tg-secret", 130)).status, 200);
		assert.deepEqual(world.tgCalls("unbanChatMember")[0].body, { chat_id: CHAT, user_id: 901, only_if_banned: true });
		assert.ok(await getJSON(world.bucket, "allow:901"));
		assert.equal(world.tgCalls("editMessageText").length, 1);

		assert.equal((await world.send(callbackQuery("gu:902", ADMIN_ID, { messageId: 102, id: "cb-gu" }), "tg-secret", 131)).status, 200);
		assert.deepEqual(world.tgCalls("unbanChatMember")[1].body, { chat_id: CHAT, user_id: 902, only_if_banned: true });
		assert.equal(await getJSON(world.bucket, "allow:902"), null);

		assert.equal((await world.send(callbackQuery("gb:903:456", ADMIN_ID, { messageId: 103, id: "cb-gb" }), "tg-secret", 132)).status, 200);
		assert.deepEqual(world.tgCalls("deleteMessage")[0].body, { chat_id: CHAT, message_id: 456 });
		assert.deepEqual(world.tgCalls("banChatMember")[0].body, { chat_id: CHAT, user_id: 903, revoke_messages: true });

		assert.equal((await world.send(callbackQuery("gi:457", ADMIN_ID, { messageId: 104, id: "cb-gi" }), "tg-secret", 133)).status, 200);
		assert.equal(world.tgCalls("editMessageText").length, 4);
		assert.match(world.tgCalls("editMessageText")[3].body.text, /ignored/i);
	}));

	it("final fix #9: preserves trailing admin audit line when editing a 4096-char log card", withWorld(async (world) => {
		const maxCard = "X".repeat(4096);
		assert.equal(
			(await world.send(callbackQuery("gi:458", ADMIN_ID, { messageId: 105, id: "cb-gi-long", text: maxCard }), "tg-secret", 134)).status,
			200,
		);
		const editedText = world.tgCalls("editMessageText")[0]?.body.text as string;
		assert.ok(editedText.length <= 4096, `expected <= 4096 chars, got ${editedText.length}`);
		assert.match(editedText, /\n\nIgnored by Daryl \(.+ ET\)$/);
	}));
});

describe("admin commands and recent-actions cap", () => {
	it("ignores non-admin DM commands and serves /guardtest, /guardmode, /guardallow, /guardunallow, /guardunban, /guardlog, /guardstatus", withWorld(async (world) => {
		// Non-admin ignored
		assert.equal((await world.send(dm(4242, "/guardstatus"), "tg-secret", 140)).status, 200);
		assert.equal(world.tgCalls("sendMessage").length, 0);

		// /guardtest scores without banning
		assert.equal((await world.send(dm(ADMIN_ID, `/guardtest ${SCREENSHOT_SCAM}`), "tg-secret", 141)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		const testReply = world.tgCalls("sendMessage").at(-1)?.body.text ?? "";
		assert.match(testReply, /R1/);
		assert.match(testReply, /score/i);
		assert.match(testReply, /folded/i);

		// /guardmode dry prevents bans and logs dry_ban until /guardmode live
		assert.equal((await world.send(dm(ADMIN_ID, "/guardmode dry"), "tg-secret", 142)).status, 200);
		assert.equal((await getJSON<GuardConfig>(world.bucket, "config.json"))?.mode, "dry");

		assert.equal((await world.send({ message: post(999, { from: { id: 950, first_name: "DryUser" }, text: SCREENSHOT_SCAM }) }, "tg-secret", 143)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);
		assert.equal(world.tgCalls("deleteMessage").length, 0);
		assert.equal((await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json"))?.[0].kind, "dry_ban");

		assert.equal((await world.send(dm(ADMIN_ID, "/guardmode live"), "tg-secret", 144)).status, 200);
		assert.equal((await getJSON<GuardConfig>(world.bucket, "config.json"))?.mode, "live");

		// /guardallow and /guardunallow
		assert.equal((await world.send(dm(ADMIN_ID, "/guardallow 960"), "tg-secret", 145)).status, 200);
		assert.ok(await getJSON(world.bucket, "allow:960"));
		assert.equal((await world.send({ message: post(999, { from: { id: 960, first_name: "Allowed" }, text: SCREENSHOT_SCAM }) }, "tg-secret", 146)).status, 200);
		assert.equal(world.tgCalls("banChatMember").length, 0);

		assert.equal((await world.send(dm(ADMIN_ID, "/guardunallow 960"), "tg-secret", 147)).status, 200);
		assert.equal(await getJSON(world.bucket, "allow:960"), null);

		// /guardunban in DM by ID and in group by reply
		assert.equal((await world.send(dm(ADMIN_ID, "/guardunban 961"), "tg-secret", 148)).status, 200);
		assert.deepEqual(world.tgCalls("unbanChatMember")[0].body, { chat_id: CHAT, user_id: 961, only_if_banned: true });

		const replyCmd = post(999, {
			from: { id: ADMIN_ID, first_name: "Daryl", username: "denson9874" },
			text: "/guardunban",
			reply_to_message: { message_id: 500, date: 1, chat: { id: CHAT }, from: { id: 962, first_name: "Target" } },
		});
		assert.equal((await world.send({ message: replyCmd }, "tg-secret", 149)).status, 200);
		assert.deepEqual(world.tgCalls("unbanChatMember")[1].body, { chat_id: CHAT, user_id: 962, only_if_banned: true });

		// /guardlog and /guardstatus
		assert.equal((await world.send(dm(ADMIN_ID, "/guardlog"), "tg-secret", 150)).status, 200);
		const logReply = world.tgCalls("sendMessage").at(-1)?.body.text ?? "";
		assert.match(logReply, /dry_ban/);

		assert.equal((await world.send(dm(ADMIN_ID, "/guardstatus"), "tg-secret", 151)).status, 200);
		const statusReply = world.tgCalls("sendMessage").at(-1)?.body.text ?? "";
		assert.match(statusReply, /mode:\s*live/i);
		assert.match(statusReply, /cas:\s*alert/i);
		assert.equal(statusReply.includes(world.env.TELEGRAM_BOT_TOKEN), false);
		assert.equal(statusReply.includes(world.env.TELEGRAM_WEBHOOK_SECRET), false);
	}));

	it("caps recent-actions.json at 50 entries keeping the newest", withWorld(async (world) => {
		for (let i = 1; i <= 55; i++) {
			const msg = post(999, { message_id: 2000 + i, from: { id: 3000 + i, first_name: `U${i}` }, text: SCREENSHOT_SCAM });
			assert.equal((await world.send({ message: msg }, "tg-secret", 300 + i)).status, 200);
		}
		const actions = await getJSON<ActionRecord[]>(world.bucket, "recent-actions.json");
		assert.equal(actions?.length, 50);
		assert.equal(actions?.[0].userId, 3055);
		assert.equal(actions?.some((a) => a.userId === 3001), false);
		assert.equal(actions?.some((a) => a.userId === 3006), true);
	}));
});
