import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApiError, Telegram, checkCas } from "../src/clients.ts";
import { deleteKey, getJSON, parseCsv, parseIdSet, putJSON, sameSecret } from "../src/env.ts";
import { ADMIN_ID, CHAT, LOG_CHAT, MemoryBucket, World } from "./world.ts";

describe("env helpers", () => {
	it("sameSecret performs constant-time equality and rejects empty strings", () => {
		assert.equal(sameSecret("abc", "abc"), true);
		assert.equal(sameSecret("abc", "abd"), false);
		assert.equal(sameSecret("", ""), false);
		assert.equal(sameSecret("ab", "abc"), false);
	});

	it("parseCsv trims, lowercases, and drops empty items", () => {
		assert.deepEqual(parseCsv(" GitHub.com, xdaforums.com , "), ["github.com", "xdaforums.com"]);
		assert.deepEqual(parseCsv(""), []);
		assert.deepEqual(parseCsv(undefined), []);
	});

	it("parseIdSet parses signed integers and ignores invalid tokens", () => {
		assert.deepEqual(parseIdSet("-1004337009139, 123, nope"), new Set([-1004337009139, 123]));
		assert.deepEqual(parseIdSet(" , 12.5, 12abc, "), new Set());
	});
});

describe("Telegram client", () => {
	const TOKEN = "987654:SECRET_BOT_TOKEN_DO_NOT_LEAK";

	it("deleteMessage returns false on 400/403 and throws ApiError on 500 without leaking token", async () => {
		for (const status of [400, 403]) {
			const tg = new Telegram(TOKEN, (async () =>
				new Response(
					JSON.stringify({
						ok: false,
						error_code: status,
						description: status === 400 ? "Bad Request: message to delete not found" : "Forbidden: message can't be deleted",
					}),
					{ status },
				)) as typeof fetch);
			const deleted = await tg.deleteMessage(-1004427242312, 42);
			assert.equal(deleted, false);
		}

		const tg500 = new Telegram(TOKEN, (async () =>
			new Response(JSON.stringify({ ok: false, error_code: 500, description: "Internal Server Error" }), { status: 500 })) as typeof fetch);
		await assert.rejects(
			() => tg500.deleteMessage(-1004427242312, 42),
			(err: unknown) => {
				if (!(err instanceof ApiError)) return false;
				assert.equal(err.status, 500);
				assert.equal(err.message.includes(TOKEN), false);
				return true;
			},
		);
	});

	it("banAndPurge sends revoke_messages: true, handles 400/403, and throws on 500", async () => {
		let captured: { url: string; body: Record<string, unknown> } | undefined;
		const tgOk = new Telegram(TOKEN, (async (url, init) => {
			captured = { url: String(url), body: JSON.parse(String(init?.body)) };
			return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
		}) as typeof fetch);

		const resOk = await tgOk.banAndPurge(-1004427242312, 555);
		assert.deepEqual(resOk, { ok: true });
		assert.match(captured!.url, /\/banChatMember$/);
		assert.deepEqual(captured!.body, { chat_id: -1004427242312, user_id: 555, revoke_messages: true });

		const tg403 = new Telegram(TOKEN, (async () =>
			new Response(JSON.stringify({ ok: false, error_code: 403, description: "Forbidden: not enough rights" }), { status: 403 })) as typeof fetch);
		const res403 = await tg403.banAndPurge(-1004427242312, 555);
		assert.equal(res403.ok, false);
		assert.ok(res403.error);
		assert.equal(res403.error.includes(TOKEN), false);

		const tg500 = new Telegram(TOKEN, (async () =>
			new Response(JSON.stringify({ ok: false, error_code: 500, description: "Internal" }), { status: 500 })) as typeof fetch);
		await assert.rejects(() => tg500.banAndPurge(-1004427242312, 555), ApiError);
	});

	it("banSenderChat calls banChatSenderChat and handles 400/403", async () => {
		let captured: { url: string; body: Record<string, unknown> } | undefined;
		const tgOk = new Telegram(TOKEN, (async (url, init) => {
			captured = { url: String(url), body: JSON.parse(String(init?.body)) };
			return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
		}) as typeof fetch);

		const ok = await tgOk.banSenderChat(-1004427242312, -100999888);
		assert.deepEqual(ok, { ok: true });
		assert.match(captured!.url, /\/banChatSenderChat$/);
		assert.deepEqual(captured!.body, { chat_id: -1004427242312, sender_chat_id: -100999888 });

		const tg400 = new Telegram(TOKEN, (async () =>
			new Response(JSON.stringify({ ok: false, error_code: 400, description: "Bad Request: CHAT_INVALID" }), { status: 400 })) as typeof fetch);
		const res400 = await tg400.banSenderChat(-1004427242312, -100999888);
		assert.equal(res400.ok, false);
		assert.ok(res400.error);
		assert.equal(res400.error.includes(TOKEN), false);
	});

	it("unbanMember calls unbanChatMember with only_if_banned: true", async () => {
		let captured: { url: string; body: Record<string, unknown> } | undefined;
		const tg = new Telegram(TOKEN, (async (url, init) => {
			captured = { url: String(url), body: JSON.parse(String(init?.body)) };
			return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
		}) as typeof fetch);

		const res = await tg.unbanMember(-1004427242312, 555);
		assert.equal(res, true);
		assert.match(captured!.url, /\/unbanChatMember$/);
		assert.deepEqual(captured!.body, { chat_id: -1004427242312, user_id: 555, only_if_banned: true });
	});

	it("never leaks bot token when fetch rejects with URL in error message", async () => {
		const tg = new Telegram(TOKEN, (async (url) => {
			throw new TypeError(`fetch failed for ${String(url)}`);
		}) as typeof fetch);

		await assert.rejects(
			() => tg.getChat(-1004427242312),
			(err: unknown) => {
				if (!(err instanceof ApiError)) return false;
				assert.equal(err.message.includes(TOKEN), false);
				return true;
			},
		);
	});
});

describe("checkCas", () => {
	it("hits api.cas.chat with AbortSignal and parses listed/unlisted responses", async () => {
		let seenUrl = "";
		let seenSignal: AbortSignal | undefined;

		const listed = await checkCas(123, (async (url, init) => {
			seenUrl = String(url);
			seenSignal = init?.signal ?? undefined;
			return new Response(JSON.stringify({ ok: true, result: { offenses: 2 } }), { status: 200 });
		}) as typeof fetch);

		assert.equal(seenUrl, "https://api.cas.chat/check?user_id=123");
		assert.ok(seenSignal instanceof AbortSignal);
		assert.deepEqual(listed, { ok: true, listed: true, offenses: 2 });

		const notListed = await checkCas(456, (async () =>
			new Response(JSON.stringify({ ok: false, description: "Not found" }), { status: 200 })) as typeof fetch);
		assert.deepEqual(notListed, { ok: true, listed: false });
	});

	it("fails open on HTTP 500 and network/timeout rejections", async () => {
		const res500 = await checkCas(123, (async () => new Response("error", { status: 500 })) as typeof fetch);
		assert.deepEqual(res500, { ok: false, listed: false });

		const resErr = await checkCas(123, (async () => {
			throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
		}) as typeof fetch);
		assert.deepEqual(resErr, { ok: false, listed: false });
	});
});

describe("R2 JSON helpers & World harness", () => {
	it("getJSON, putJSON, and deleteKey round-trip values in MemoryBucket", async () => {
		const bucket = new MemoryBucket();
		assert.equal(await getJSON(bucket, "missing"), null);
		await putJSON(bucket, "k", { ok: true, count: 2 });
		assert.deepEqual(await getJSON(bucket, "k"), { ok: true, count: 2 });
		await deleteKey(bucket, "k");
		assert.equal(await getJSON(bucket, "k"), null);
	});

	it("World mocks Telegram methods, CAS toggles, and restores global fetch", async () => {
		const realFetch = globalThis.fetch;
		const world = new World();
		try {
			const tg = new Telegram(world.env.TELEGRAM_BOT_TOKEN);
			const chat = await tg.getChat(CHAT);
			assert.equal(chat.title, world.groupTitle);
			const admins = await tg.getChatAdministrators(CHAT);
			assert.ok(admins.some((a) => a.user.id === ADMIN_ID));

			const logId = await tg.sendLog(LOG_CHAT, "evidence", { inline_keyboard: [[{ text: "Unban", callback_data: "gu:42" }]] });
			assert.equal(typeof logId, "number");
			await tg.sendDM(ADMIN_ID, "status");
			await tg.answerCallback("cb1", "done", true);
			await tg.editMessageText(LOG_CHAT, logId, "updated");
			assert.equal(world.tgCalls("sendMessage").length, 2);

			world.failAdmins = true;
			await assert.rejects(() => tg.getChatAdministrators(CHAT), ApiError);

			world.casListed.add(999);
			world.casOffenses.set(999, 3);
			assert.deepEqual(await checkCas(999), { ok: true, listed: true, offenses: 3 });
			assert.equal(world.casCalls.length, 1);

			world.casStatus = 500;
			assert.deepEqual(await checkCas(999), { ok: false, listed: false });

			world.casThrow = true;
			assert.deepEqual(await checkCas(999), { ok: false, listed: false });

			world.setCasMode("ban");
			assert.equal(world.env.CAS_MODE, "ban");

			const res = await world.send({ message: { message_id: 1, date: 1, chat: { id: CHAT }, text: "hi" } });
			assert.equal(res.status, 200);
		} finally {
			world.restore();
		}
		assert.equal(globalThis.fetch, realFetch);
	});
});
