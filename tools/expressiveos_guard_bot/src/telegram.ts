// Webhook handler, enforcement, evidence cards, inline callbacks, and admin commands.

import {
	ApiError,
	Telegram,
	checkCas,
	type TelegramChatMember,
	type TelegramUser,
} from "./clients.ts";
import {
	deleteKey,
	getJSON,
	parseCsv,
	parseIdSet,
	putJSON,
	sameSecret,
	type ActionRecord,
	type AdminCache,
	type AdminRecord,
	type BotEnv,
	type CasCache,
	type CasMode,
	type ChatCache,
	type GuardConfig,
	type RuntimeMode,
} from "./env.ts";
import type { GuardMessage } from "./normalize.ts";
import { evaluateMessage } from "./rules.ts";

export interface ChatMemberUpdated {
	chat: { id: number; type?: string; title?: string; username?: string };
	from: TelegramUser;
	date: number;
	old_chat_member: TelegramChatMember & { is_member?: boolean };
	new_chat_member: TelegramChatMember & { is_member?: boolean };
}

export interface CallbackQuery {
	id: string;
	from: TelegramUser;
	message?: GuardMessage;
	data?: string;
}

export interface Update {
	update_id: number;
	message?: GuardMessage;
	edited_message?: GuardMessage;
	chat_member?: ChatMemberUpdated;
	callback_query?: CallbackQuery;
}

const MAX_TRIES = 5;
const CHAT_CACHE_TTL = 3600;
const ADMIN_CACHE_TTL = 600;
const CAS_CACHE_TTL = 7 * 86400;
const MAX_RECENT_ACTIONS = 50;
const MAX_TELEGRAM_TEXT = 4096;
const MAX_SNIPPET = 1200;
const MAX_CALLBACK_BYTES = 64;

const CB_ALLOW_RE = /^(ga|gu):(\d+)$/;
const CB_BAN_RE = /^gb:(\d+):(\d+)$/;
const CB_IGNORE_RE = /^gi:(\d+)$/;
const GUARD_CMD_RE = /^\/(guard(?:status|mode|allow|unallow|unban|log|test))(?:@\w+)?(?:\s+([\s\S]*))?$/i;

const encoder = new TextEncoder();

interface HandlerCtx {
	env: BotEnv;
	tg: Telegram;
	fetchImpl: typeof fetch;
	chatId: number;
	logChatId: number | null;
	now: number;
	config: GuardConfig;
	mode: RuntimeMode;
	casMode: CasMode;
	minBanScore: number;
	alertScore: number;
	allowHosts: Set<string>;
	allowTgHandles: Set<string>;
	allowChannelIds: Set<number>;
	allowBotIds: Set<number>;
}

export function parseCasMode(raw?: string): CasMode {
	const value = (raw ?? "").trim().toLowerCase();
	if (value === "off" || value === "alert" || value === "ban") return value;
	return "alert";
}

export function parseOptionalChatId(raw?: string): number | null {
	const trimmed = (raw ?? "").trim();
	if (!/^-?\d+$/.test(trimmed)) return null;
	const parsed = Number(trimmed);
	return Number.isSafeInteger(parsed) && parsed !== 0 ? parsed : null;
}

export function resolveMode(config: GuardConfig | null, env: BotEnv): RuntimeMode {
	if (config?.mode === "live" || config?.mode === "dry") return config.mode;
	return (env.DRY_RUN ?? "").trim().toLowerCase() === "true" ? "dry" : "live";
}

function parseScore(raw: string | undefined, fallback: number): number {
	const n = Number(raw);
	return Number.isFinite(n) && n > 0 ? n : fallback;
}

function parsePositiveId(raw: string | undefined): number | null {
	const trimmed = (raw ?? "").trim();
	if (!/^\d+$/.test(trimmed)) return null;
	const parsed = Number(trimmed);
	return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export function redactSecrets(text: string, env: BotEnv): string {
	let out = text;
	if (env.TELEGRAM_BOT_TOKEN) out = out.split(env.TELEGRAM_BOT_TOKEN).join("[REDACTED]");
	if (env.TELEGRAM_WEBHOOK_SECRET) out = out.split(env.TELEGRAM_WEBHOOK_SECRET).join("[REDACTED]");
	return out;
}

/** "Nov 5, 2026, 4:50 AM ET" */
export function easternTime(unixSeconds: number): string {
	const formatted = new Intl.DateTimeFormat("en-US", {
		timeZone: "America/New_York",
		year: "numeric",
		month: "short",
		day: "numeric",
		hour: "numeric",
		minute: "2-digit",
	}).format(new Date(unixSeconds * 1000));
	return `${formatted} ET`;
}

function truncate(text: string, maxLen: number): string {
	if (text.length <= maxLen) return text;
	return `${text.slice(0, Math.max(0, maxLen - 3))}...`;
}

function displayName(user?: TelegramUser, senderChat?: { title?: string; username?: string }): { name: string; username?: string } {
	if (senderChat) {
		return {
			name: senderChat.title || senderChat.username || "Channel",
			...(senderChat.username ? { username: senderChat.username } : {}),
		};
	}
	const name = [user?.first_name, user?.last_name].filter(Boolean).join(" ") || user?.username || String(user?.id ?? "Unknown");
	return { name, ...(user?.username ? { username: user.username } : {}) };
}

function isMemberAdmin(member: TelegramChatMember): boolean {
	return member.status === "creator" || member.status === "administrator";
}

function makeContext(env: BotEnv, config: GuardConfig, fetchImpl: typeof fetch): HandlerCtx {
	const chatId = Number(env.CHAT_ID);
	return {
		env,
		tg: new Telegram(env.TELEGRAM_BOT_TOKEN, fetchImpl),
		fetchImpl,
		chatId,
		logChatId: parseOptionalChatId(env.LOG_CHAT_ID),
		now: Math.floor(Date.now() / 1000),
		config,
		mode: resolveMode(config, env),
		casMode: parseCasMode(env.CAS_MODE),
		minBanScore: parseScore(env.MIN_BAN_SCORE, 100),
		alertScore: parseScore(env.ALERT_SCORE, 60),
		allowHosts: new Set(parseCsv(env.ALLOW_HOSTS)),
		allowTgHandles: new Set(parseCsv(env.ALLOW_TG_HANDLES).map((h) => h.replace(/^@+/, ""))),
		allowChannelIds: parseIdSet(env.ALLOW_CHANNEL_IDS),
		allowBotIds: parseIdSet(env.ALLOW_BOT_IDS),
	};
}

export async function handleTelegram(
	request: Request,
	env: BotEnv,
	fetchImpl: typeof fetch = globalThis.fetch,
): Promise<Response> {
	if (!sameSecret(request.headers.get("X-Telegram-Bot-Api-Secret-Token") ?? "", env.TELEGRAM_WEBHOOK_SECRET)) {
		return new Response("Unauthorized", { status: 401 });
	}

	let update: Update;
	try {
		update = (await request.json()) as Update;
	} catch {
		return new Response("Bad Request", { status: 400 });
	}
	if (!update || typeof update !== "object" || !Number.isInteger(update.update_id)) {
		return new Response("Bad Request", { status: 400 });
	}

	const seenKey = `seen:${update.update_id}`;
	if (await getJSON<boolean>(env.STATE, seenKey)) {
		return new Response("ok");
	}

	const triesKey = `tries:${update.update_id}`;
	const tries = ((await getJSON<number>(env.STATE, triesKey)) ?? 0) + 1;
	await putJSON(env.STATE, triesKey, tries);

	try {
		const config = (await getJSON<GuardConfig>(env.STATE, "config.json")) ?? {};
		const ctx = makeContext(env, config, fetchImpl);
		await handleUpdate(update, ctx);
	} catch (err) {
		const message = redactSecrets(err instanceof Error ? err.message : String(err), env);
		console.error(JSON.stringify({ event: "update_error", update_id: update.update_id, tries, error: message }));
		if (tries < MAX_TRIES) {
			return new Response("retry", { status: 500 });
		}
	}

	await putJSON(env.STATE, seenKey, true);
	return new Response("ok");
}

async function handleUpdate(update: Update, ctx: HandlerCtx): Promise<void> {
	if (update.callback_query) {
		await onCallbackQuery(update.callback_query, ctx);
		return;
	}
	if (update.chat_member) {
		await onChatMember(update.chat_member, ctx);
		return;
	}
	if (update.edited_message) {
		await onGroupMessage(update.edited_message, true, ctx);
		return;
	}
	if (update.message) {
		if (update.message.chat.type === "private") {
			await onPrivateMessage(update.message, ctx);
			return;
		}
		await onGroupMessage(update.message, false, ctx);
	}
}

async function getAdminCache(ctx: HandlerCtx): Promise<AdminCache | null> {
	const cached = await getJSON<AdminCache>(ctx.env.STATE, "admin-cache.json");
	if (cached && ctx.now - cached.fetchedAt < ADMIN_CACHE_TTL) {
		return cached;
	}
	try {
		const list = await ctx.tg.getChatAdministrators(ctx.chatId);
		if (list.length === 0) {
			console.error(JSON.stringify({ event: "admin_cache_empty", has_stale: Boolean(cached) }));
			return cached ?? null;
		}
		const admins: AdminRecord[] = list.map((member) => {
			const identity = displayName(member.user);
			return {
				id: member.user.id,
				name: identity.name,
				...(identity.username ? { username: identity.username } : {}),
			};
		});
		const fresh: AdminCache = { fetchedAt: ctx.now, admins };
		await putJSON(ctx.env.STATE, "admin-cache.json", fresh);
		return fresh;
	} catch (err) {
		const msg = redactSecrets(err instanceof Error ? err.message : String(err), ctx.env);
		console.error(JSON.stringify({ event: "admin_cache_error", has_stale: Boolean(cached), error: msg }));
		return cached ?? null;
	}
}

async function getChatCache(ctx: HandlerCtx, fallback?: { title?: string; username?: string }): Promise<ChatCache> {
	const cached = await getJSON<ChatCache>(ctx.env.STATE, "chat-cache.json");
	if (cached && ctx.now - cached.fetchedAt < CHAT_CACHE_TTL) {
		return cached;
	}
	try {
		const chat = await ctx.tg.getChat(ctx.chatId);
		const fresh: ChatCache = {
			fetchedAt: ctx.now,
			title: chat.title ?? fallback?.title ?? "",
			...(chat.username ? { username: chat.username } : fallback?.username ? { username: fallback.username } : {}),
		};
		await putJSON(ctx.env.STATE, "chat-cache.json", fresh);
		return fresh;
	} catch (err) {
		const msg = redactSecrets(err instanceof Error ? err.message : String(err), ctx.env);
		console.warn(JSON.stringify({ event: "chat_cache_error", has_stale: Boolean(cached), error: msg }));
		if (cached) return cached;
		return {
			fetchedAt: ctx.now,
			title: fallback?.title ?? "",
			...(fallback?.username ? { username: fallback.username } : {}),
		};
	}
}

async function getCasState(userId: number, ctx: HandlerCtx): Promise<CasCache> {
	const key = `cas:${userId}`;
	const cached = await getJSON<CasCache>(ctx.env.STATE, key);
	if (cached && ctx.now - cached.checkedAt < CAS_CACHE_TTL) {
		return cached;
	}
	const res = await checkCas(userId, ctx.fetchImpl);
	if (!res.ok) {
		// Fail open without caching transient errors or timeouts.
		return { checkedAt: ctx.now, listed: false };
	}
	const next: CasCache = {
		checkedAt: ctx.now,
		listed: res.listed,
		...(typeof res.offenses === "number" ? { offenses: res.offenses } : {}),
		...(res.listed && cached?.alertedAt ? { alertedAt: cached.alertedAt } : {}),
	};
	await putJSON(ctx.env.STATE, key, next);
	return next;
}

async function appendAction(ctx: HandlerCtx, record: ActionRecord): Promise<void> {
	const existing = (await getJSON<ActionRecord[]>(ctx.env.STATE, "recent-actions.json")) ?? [];
	const deduped = existing.filter((entry) => entry.id !== record.id);
	const next = [record, ...deduped].slice(0, MAX_RECENT_ACTIONS);
	await putJSON(ctx.env.STATE, "recent-actions.json", next);
}

function buildEvidenceMarkup(record: ActionRecord, isBan: boolean): Record<string, unknown> | undefined {
	if (record.userId === undefined) return undefined;
	if (isBan) {
		return {
			inline_keyboard: [
				[
					{ text: "Unban + Allow", callback_data: `ga:${record.userId}` },
					{ text: "Unban", callback_data: `gu:${record.userId}` },
				],
			],
		};
	}
	const msgId = record.messageId ?? 0;
	return {
		inline_keyboard: [
			[
				{ text: "Ban & Delete", callback_data: `gb:${record.userId}:${msgId}` },
				{ text: "Ignore", callback_data: `gi:${msgId}` },
			],
		],
	};
}

function formatEvidenceCard(record: ActionRecord, isBan: boolean): string {
	let header = "⚠️ ALERT";
	if (record.kind === "ban") {
		header = record.senderChatId !== undefined ? "🚫 CHANNEL BANNED" : "🚫 BANNED & PURGED";
	} else if (record.kind === "dry_ban") {
		header = "🧪 DRY RUN — WOULD BAN";
	} else if (record.kind === "cas_join") {
		header = isBan ? "🚫 CAS JOIN BAN" : "⚠️ CAS JOIN ALERT";
	} else if (record.kind === "cas_msg") {
		header = "⚠️ CAS MESSAGE ALERT";
	}

	const targetId = record.userId ?? record.senderChatId ?? "?";
	const targetLabel = `${record.name}${record.username ? ` (@${record.username})` : ""} [id:${targetId}]`;
	const lines = [
		header,
		`When: ${easternTime(record.at)}`,
		`Target: ${targetLabel}`,
		`Topic: ${record.topic}${record.messageId !== undefined ? ` | Msg: ${record.messageId}` : ""}`,
		`Edited: ${record.edited ? "yes" : "no"}`,
		`Score: ${record.score}`,
		`Rules: ${record.rules.length ? record.rules.join(", ") : "none"}`,
	];
	if (record.urls.length) {
		lines.push(`URLs: ${truncate(record.urls.join(", "), 500)}`);
	}
	if (record.note) {
		lines.push(`Note: ${truncate(record.note, 400)}`);
	}
	if (record.rawText) {
		lines.push(`Raw: ${truncate(record.rawText, MAX_SNIPPET)}`);
	}
	if (record.foldedText) {
		lines.push(`Folded: ${truncate(record.foldedText, MAX_SNIPPET)}`);
	}
	return truncate(lines.join("\n"), MAX_TELEGRAM_TEXT);
}

async function postLogCard(ctx: HandlerCtx, record: ActionRecord, isBan: boolean): Promise<void> {
	if (ctx.logChatId === null) return;
	const text = formatEvidenceCard(record, isBan);
	const markup = buildEvidenceMarkup(record, isBan);
	try {
		await ctx.tg.sendLog(ctx.logChatId, text, markup);
	} catch (err) {
		const msg = redactSecrets(err instanceof Error ? err.message : String(err), ctx.env);
		console.error(JSON.stringify({ event: "log_card_error", action_id: record.id, error: msg }));
		if (err instanceof ApiError && (err.status === 400 || err.status === 403)) {
			return;
		}
		throw err;
	}
}

async function onGroupMessage(msg: GuardMessage, edited: boolean, ctx: HandlerCtx): Promise<void> {
	if (msg.chat.id !== ctx.chatId) return;

	if (!edited && (await tryGroupUnbanCommand(msg, ctx))) {
		return;
	}

	const adminCache = await getAdminCache(ctx);
	if (adminCache === null) {
		console.error(
			JSON.stringify({
				event: "skip_ban_no_admin_cache",
				message_id: msg.message_id,
				edited,
			}),
		);
		return;
	}

	const chatCache = await getChatCache(ctx, { title: msg.chat.title, username: msg.chat.username });
	const allowUserIds = new Set<number>();
	if (msg.from && !msg.sender_chat) {
		if (await getJSON<unknown>(ctx.env.STATE, `allow:${msg.from.id}`)) {
			allowUserIds.add(msg.from.id);
		}
	}

	const baseEval = {
		chatId: ctx.chatId,
		groupTitle: chatCache.title,
		...(chatCache.username ? { groupUsername: chatCache.username } : {}),
		admins: adminCache.admins,
		allowHosts: ctx.allowHosts,
		allowTgHandles: ctx.allowTgHandles,
		allowChannelIds: ctx.allowChannelIds,
		allowBotIds: ctx.allowBotIds,
		allowUserIds,
		minBanScore: ctx.minBanScore,
		alertScore: ctx.alertScore,
		casMode: ctx.casMode,
		edited,
	};

	let verdict = evaluateMessage(msg, { ...baseEval, casListed: false });
	if (verdict.exemptReason) return;

	let casState: CasCache | null = null;
	if (verdict.action !== "ban" && ctx.casMode !== "off" && msg.from && !msg.sender_chat && !msg.from.is_bot) {
		casState = await getCasState(msg.from.id, ctx);
		if (casState.listed) {
			verdict = evaluateMessage(msg, { ...baseEval, casListed: true });
		}
	}

	const isCasOnlyAlert =
		Boolean(casState?.listed) &&
		ctx.casMode === "alert" &&
		(verdict.action === "none" || (verdict.action === "alert" && verdict.rules.length === 1 && verdict.rules[0] === "R7:cas"));

	if (verdict.action === "none" && !isCasOnlyAlert) return;

	if (
		isCasOnlyAlert &&
		casState?.alertedAt &&
		ctx.now - casState.alertedAt < CAS_CACHE_TTL
	) {
		return;
	}

	const topic = msg.message_thread_id ?? 0;
	const identity = displayName(msg.from, msg.sender_chat);
	const isChannel = Boolean(msg.sender_chat && msg.sender_chat.id !== ctx.chatId);
	const userId = isChannel ? undefined : msg.from?.id;
	const senderChatId = isChannel ? msg.sender_chat!.id : undefined;

	if (verdict.action === "ban") {
		const isDry = ctx.mode === "dry";
		const actionId = isDry
			? `dry_ban:${ctx.chatId}:${msg.message_id}:${edited}`
			: `ban:${ctx.chatId}:${msg.message_id}:${edited}`;
		if (await getJSON<unknown>(ctx.env.STATE, `action-done:${actionId}`)) return;

		const notes: string[] = [];
		if (!isDry) {
			const deleted = await ctx.tg.deleteMessage(ctx.chatId, msg.message_id);
			if (!deleted) {
				notes.push("delete failed (400/403 or missing)");
			}
			const banRes = isChannel
				? await ctx.tg.banSenderChat(ctx.chatId, senderChatId!)
				: userId !== undefined
					? await ctx.tg.banAndPurge(ctx.chatId, userId)
					: { ok: false, error: "missing target id" };
			if (!banRes.ok) {
				notes.push(`ban failed: ${redactSecrets(banRes.error ?? "400/403", ctx.env)}`);
			}
		}

		const record: ActionRecord = {
			id: actionId,
			kind: isDry ? "dry_ban" : "ban",
			...(userId !== undefined ? { userId } : {}),
			...(senderChatId !== undefined ? { senderChatId } : {}),
			name: identity.name,
			...(identity.username ? { username: identity.username } : {}),
			topic,
			messageId: msg.message_id,
			edited,
			score: verdict.score,
			rules: verdict.rules,
			rawText: truncate(verdict.norm.views.raw, MAX_SNIPPET),
			foldedText: truncate(verdict.norm.views.folded, MAX_SNIPPET),
			urls: verdict.norm.urls.map((u) => u.raw).slice(0, 10),
			...(notes.length ? { note: notes.join("; ") } : {}),
			at: ctx.now,
		};
		await appendAction(ctx, record);
		await postLogCard(ctx, record, !isDry);
		await putJSON(ctx.env.STATE, `action-done:${actionId}`, { at: ctx.now });
		return;
	}

	const kind: ActionRecord["kind"] = isCasOnlyAlert ? "cas_msg" : "alert";
	const actionId = `${kind}:${ctx.chatId}:${msg.message_id}:${edited}`;
	if (await getJSON<unknown>(ctx.env.STATE, `action-done:${actionId}`)) return;

	const casNote =
		casState?.listed && typeof casState.offenses === "number"
			? `CAS listed (${casState.offenses} offense${casState.offenses === 1 ? "" : "s"})`
			: casState?.listed
				? "CAS listed"
				: undefined;
	const record: ActionRecord = {
		id: actionId,
		kind,
		...(userId !== undefined ? { userId } : {}),
		...(senderChatId !== undefined ? { senderChatId } : {}),
		name: identity.name,
		...(identity.username ? { username: identity.username } : {}),
		topic,
		messageId: msg.message_id,
		edited,
		score: verdict.score,
		rules: verdict.rules,
		rawText: truncate(verdict.norm.views.raw, MAX_SNIPPET),
		foldedText: truncate(verdict.norm.views.folded, MAX_SNIPPET),
		urls: verdict.norm.urls.map((u) => u.raw).slice(0, 10),
		...(casNote ? { note: casNote } : {}),
		at: ctx.now,
	};
	await appendAction(ctx, record);
	await postLogCard(ctx, record, false);
	if (casState?.listed && msg.from && !isChannel) {
		await putJSON(ctx.env.STATE, `cas:${msg.from.id}`, { ...casState, alertedAt: ctx.now });
	}
	await putJSON(ctx.env.STATE, `action-done:${actionId}`, { at: ctx.now });
}

async function onChatMember(cm: ChatMemberUpdated, ctx: HandlerCtx): Promise<void> {
	if (cm.chat.id !== ctx.chatId) return;
	if (ctx.casMode === "off") return;

	const oldStatus = cm.old_chat_member.status;
	const newStatus = cm.new_chat_member.status;
	const wasOut = oldStatus === "left" || oldStatus === "kicked";
	const isNowIn = newStatus === "member" || (newStatus === "restricted" && cm.new_chat_member.is_member !== false);
	if (!wasOut || !isNowIn) return;

	const user = cm.new_chat_member.user;
	if (user.is_bot) return;
	if (await getJSON<unknown>(ctx.env.STATE, `allow:${user.id}`)) return;

	const adminCache = await getAdminCache(ctx);
	if (adminCache === null) {
		if (ctx.casMode === "ban") {
			console.error(JSON.stringify({ event: "skip_cas_ban_no_admin_cache", user_id: user.id }));
			return;
		}
	} else if (adminCache.admins.some((a) => a.id === user.id)) {
		return;
	}

	const casState = await getCasState(user.id, ctx);
	if (!casState.listed) return;

	const identity = displayName(user);
	const offensesNote =
		typeof casState.offenses === "number"
			? `CAS listed (${casState.offenses} offense${casState.offenses === 1 ? "" : "s"})`
			: "CAS listed";

	if (ctx.casMode === "alert") {
		if (casState.alertedAt && ctx.now - casState.alertedAt < CAS_CACHE_TTL) return;
		const actionId = `cas_join:${ctx.chatId}:${user.id}:${cm.date}`;
		if (await getJSON<unknown>(ctx.env.STATE, `action-done:${actionId}`)) return;

		const record: ActionRecord = {
			id: actionId,
			kind: "cas_join",
			userId: user.id,
			name: identity.name,
			...(identity.username ? { username: identity.username } : {}),
			topic: 0,
			edited: false,
			score: 50,
			rules: ["R7:cas"],
			rawText: "",
			foldedText: "",
			urls: [],
			note: offensesNote,
			at: ctx.now,
		};
		await appendAction(ctx, record);
		await postLogCard(ctx, record, false);
		await putJSON(ctx.env.STATE, `cas:${user.id}`, { ...casState, alertedAt: ctx.now });
		await putJSON(ctx.env.STATE, `action-done:${actionId}`, { at: ctx.now });
		return;
	}

	const isDry = ctx.mode === "dry";
	const actionId = isDry
		? `cas_join_dry:${ctx.chatId}:${user.id}:${cm.date}`
		: `cas_join:${ctx.chatId}:${user.id}:${cm.date}`;
	if (await getJSON<unknown>(ctx.env.STATE, `action-done:${actionId}`)) return;

	const notes = [offensesNote];
	if (!isDry) {
		const banRes = await ctx.tg.banAndPurge(ctx.chatId, user.id);
		if (!banRes.ok) {
			notes.push(`ban failed: ${redactSecrets(banRes.error ?? "400/403", ctx.env)}`);
		}
	}

	const record: ActionRecord = {
		id: actionId,
		kind: isDry ? "dry_ban" : "cas_join",
		userId: user.id,
		name: identity.name,
		...(identity.username ? { username: identity.username } : {}),
		topic: 0,
		edited: false,
		score: 100,
		rules: ["R7:cas"],
		rawText: "",
		foldedText: "",
		urls: [],
		note: notes.join("; "),
		at: ctx.now,
	};
	await appendAction(ctx, record);
	await postLogCard(ctx, record, !isDry);
	await putJSON(ctx.env.STATE, `action-done:${actionId}`, { at: ctx.now });
}

async function editLogCard(ctx: HandlerCtx, query: CallbackQuery, statusLine: string): Promise<void> {
	if (ctx.logChatId === null || !query.message) return;
	const base = query.message.text ?? query.message.caption ?? "";
	const maxBase = Math.max(0, MAX_TELEGRAM_TEXT - statusLine.length - 2);
	const next =
		base && maxBase > 0
			? `${truncate(base, maxBase)}\n\n${statusLine}`
			: truncate(statusLine, MAX_TELEGRAM_TEXT);
	try {
		await ctx.tg.editMessageText(ctx.logChatId, query.message.message_id, next);
	} catch (err) {
		if (err instanceof ApiError && (err.status === 400 || err.status === 403)) {
			console.warn(JSON.stringify({ event: "edit_card_ignored", error: redactSecrets(err.message, ctx.env) }));
			return;
		}
		throw err;
	}
}

async function onCallbackQuery(query: CallbackQuery, ctx: HandlerCtx): Promise<void> {
	if (!query.message || ctx.logChatId === null || query.message.chat.id !== ctx.logChatId) return;

	let member: TelegramChatMember;
	try {
		member = await ctx.tg.getChatMember(ctx.chatId, query.from.id);
	} catch (err) {
		console.error(
			JSON.stringify({
				event: "callback_admin_check_error",
				error: redactSecrets(err instanceof Error ? err.message : String(err), ctx.env),
			}),
		);
		await ctx.tg.answerCallback(query.id, "Admin check unavailable", true).catch(() => {});
		return;
	}

	if (!isMemberAdmin(member)) {
		await ctx.tg.answerCallback(query.id, "Admins only", true).catch(() => {});
		return;
	}

	const data = typeof query.data === "string" ? query.data : "";
	if (!data || encoder.encode(data).byteLength > MAX_CALLBACK_BYTES) {
		await ctx.tg.answerCallback(query.id, "Invalid action", true).catch(() => {});
		return;
	}

	const actor = displayName(query.from).name;
	const stamp = easternTime(ctx.now);

	const allowMatch = CB_ALLOW_RE.exec(data);
	if (allowMatch) {
		const action = allowMatch[1];
		const userId = parsePositiveId(allowMatch[2]);
		if (userId === null) {
			await ctx.tg.answerCallback(query.id, "Invalid user ID", true).catch(() => {});
			return;
		}
		const unbanned = await ctx.tg.unbanMember(ctx.chatId, userId);
		if (action === "ga") {
			await putJSON(ctx.env.STATE, `allow:${userId}`, { at: ctx.now, by: query.from.id });
			const summary = unbanned
				? `Unbanned and allowlisted by ${actor} (${stamp})`
				: `Allowlisted by ${actor} (${stamp}); unban returned 400/403`;
			await editLogCard(ctx, query, summary);
			await ctx.tg.answerCallback(query.id, unbanned ? "Unbanned & allowlisted" : "Allowlisted (unban failed)").catch(() => {});
		} else {
			const summary = unbanned
				? `Unbanned by ${actor} (${stamp})`
				: `Unban failed (400/403) — requested by ${actor} (${stamp})`;
			await editLogCard(ctx, query, summary);
			await ctx.tg.answerCallback(query.id, unbanned ? "Unbanned" : "Unban failed (400/403)").catch(() => {});
		}
		return;
	}

	const banMatch = CB_BAN_RE.exec(data);
	if (banMatch) {
		const userId = parsePositiveId(banMatch[1]);
		const msgId = Number(banMatch[2]);
		if (userId === null || !Number.isSafeInteger(msgId) || msgId < 0) {
			await ctx.tg.answerCallback(query.id, "Invalid target", true).catch(() => {});
			return;
		}
		const notes: string[] = [];
		if (msgId > 0) {
			const deleted = await ctx.tg.deleteMessage(ctx.chatId, msgId);
			if (!deleted) notes.push("delete failed (400/403)");
		}
		const banRes = await ctx.tg.banAndPurge(ctx.chatId, userId);
		if (!banRes.ok) {
			notes.push(`ban failed: ${redactSecrets(banRes.error ?? "400/403", ctx.env)}`);
		}
		const summary = notes.length
			? `Ban action by ${actor} (${stamp}): ${notes.join("; ")}`
			: `Banned & purged by ${actor} (${stamp})`;
		await editLogCard(ctx, query, summary);
		await ctx.tg.answerCallback(query.id, banRes.ok ? "Banned & purged" : "Ban failed (400/403)").catch(() => {});
		return;
	}

	const ignoreMatch = CB_IGNORE_RE.exec(data);
	if (ignoreMatch) {
		const msgId = Number(ignoreMatch[1]);
		if (!Number.isSafeInteger(msgId) || msgId < 0) {
			await ctx.tg.answerCallback(query.id, "Invalid message ID", true).catch(() => {});
			return;
		}
		await editLogCard(ctx, query, `Ignored by ${actor} (${stamp})`);
		await ctx.tg.answerCallback(query.id, "Ignored").catch(() => {});
		return;
	}

	await ctx.tg.answerCallback(query.id, "Invalid action", true).catch(() => {});
}

async function isVerifiedSenderAdmin(msg: GuardMessage, ctx: HandlerCtx): Promise<boolean> {
	if (msg.sender_chat?.id === ctx.chatId) return true;
	if (!msg.from || msg.from.is_bot) return false;
	try {
		const member = await ctx.tg.getChatMember(ctx.chatId, msg.from.id);
		return isMemberAdmin(member);
	} catch (err) {
		console.error(
			JSON.stringify({
				event: "admin_verify_error",
				error: redactSecrets(err instanceof Error ? err.message : String(err), ctx.env),
			}),
		);
		return false;
	}
}

async function tryGroupUnbanCommand(msg: GuardMessage, ctx: HandlerCtx): Promise<boolean> {
	const match = GUARD_CMD_RE.exec((msg.text ?? "").trim());
	if (!match || match[1].toLowerCase() !== "guardunban") return false;
	if (!(await isVerifiedSenderAdmin(msg, ctx))) return false;

	const replyMsg = msg.reply_to_message;
	const isTopicRoot = Boolean(msg.is_topic_message && replyMsg && replyMsg.message_id === msg.message_thread_id);
	const targetId = parsePositiveId(match[2]) ?? (!isTopicRoot ? replyMsg?.from?.id ?? null : null);

	if (targetId === null) {
		await ctx.tg.call("sendMessage", {
			chat_id: ctx.chatId,
			reply_to_message_id: msg.message_id,
			text: "Usage: /guardunban <user_id> or reply to a user's message with /guardunban",
			link_preview_options: { is_disabled: true },
		}).catch(() => {});
		return true;
	}

	const ok = await ctx.tg.unbanMember(ctx.chatId, targetId);
	await ctx.tg.call("sendMessage", {
		chat_id: ctx.chatId,
		reply_to_message_id: msg.message_id,
		text: ok ? `Unbanned ${targetId}.` : `Unban returned 400/403 for ${targetId}.`,
		link_preview_options: { is_disabled: true },
	}).catch(() => {});
	return true;
}

async function onPrivateMessage(msg: GuardMessage, ctx: HandlerCtx): Promise<void> {
	if (!msg.from || msg.from.is_bot) return;
	const match = GUARD_CMD_RE.exec((msg.text ?? "").trim());
	if (!match) return;
	if (!(await isVerifiedSenderAdmin(msg, ctx))) return;

	const cmd = match[1].toLowerCase();
	const arg = (match[2] ?? "").trim();
	const dmChatId = msg.chat.id;

	if (cmd === "guardstatus") {
		const [adminCache, recent, botMember] = await Promise.all([
			getJSON<AdminCache>(ctx.env.STATE, "admin-cache.json"),
			getJSON<ActionRecord[]>(ctx.env.STATE, "recent-actions.json"),
			ctx.tg.getChatMember(ctx.chatId, Number(ctx.env.TELEGRAM_BOT_TOKEN.split(":")[0])).catch(() => null),
		]);
		const lines = [
			`ExpressiveOS Guard Status (${easternTime(ctx.now)})`,
			`Mode: ${ctx.mode}`,
			`CAS: ${ctx.casMode}`,
			`Scores: ban>=${ctx.minBanScore}, alert>=${ctx.alertScore}`,
			`Log chat configured: ${ctx.logChatId !== null ? "yes" : "no"}`,
			`Admins cached: ${adminCache ? `${adminCache.admins.length} (${easternTime(adminCache.fetchedAt)})` : "none"}`,
			`Recent actions: ${recent?.length ?? 0}`,
			botMember
				? `Bot rights: status=${botMember.status}, restrict=${botMember.status === "creator" || Boolean(botMember.can_restrict_members)}, delete=${botMember.status === "creator" || Boolean(botMember.can_delete_messages)}`
				: "Bot rights: unavailable",
		];
		await ctx.tg.sendDM(dmChatId, lines.join("\n"));
		return;
	}

	if (cmd === "guardmode") {
		const nextMode = arg.toLowerCase();
		if (nextMode !== "live" && nextMode !== "dry") {
			await ctx.tg.sendDM(dmChatId, `Current mode: ${ctx.mode}\nUsage: /guardmode live|dry`);
			return;
		}
		await putJSON(ctx.env.STATE, "config.json", { ...ctx.config, mode: nextMode } satisfies GuardConfig);
		await ctx.tg.sendDM(dmChatId, `Guard mode set to ${nextMode}.`);
		return;
	}

	if (cmd === "guardallow") {
		const userId = parsePositiveId(arg);
		if (userId === null) {
			await ctx.tg.sendDM(dmChatId, "Usage: /guardallow <user_id>");
			return;
		}
		await putJSON(ctx.env.STATE, `allow:${userId}`, { at: ctx.now, by: msg.from.id });
		await ctx.tg.sendDM(dmChatId, `Allowlisted ${userId}.`);
		return;
	}

	if (cmd === "guardunallow") {
		const userId = parsePositiveId(arg);
		if (userId === null) {
			await ctx.tg.sendDM(dmChatId, "Usage: /guardunallow <user_id>");
			return;
		}
		await deleteKey(ctx.env.STATE, `allow:${userId}`);
		await ctx.tg.sendDM(dmChatId, `Removed ${userId} from allowlist.`);
		return;
	}

	if (cmd === "guardunban") {
		const userId = parsePositiveId(arg);
		if (userId === null) {
			await ctx.tg.sendDM(dmChatId, "Usage: /guardunban <user_id>");
			return;
		}
		const ok = await ctx.tg.unbanMember(ctx.chatId, userId);
		await ctx.tg.sendDM(dmChatId, ok ? `Unbanned ${userId}.` : `Unban returned 400/403 for ${userId}.`);
		return;
	}

	if (cmd === "guardlog") {
		const requested = parsePositiveId(arg) ?? 10;
		const limit = Math.min(Math.max(requested, 1), 20);
		const actions = (await getJSON<ActionRecord[]>(ctx.env.STATE, "recent-actions.json")) ?? [];
		if (!actions.length) {
			await ctx.tg.sendDM(dmChatId, "No recent guard actions.");
			return;
		}
		const lines = actions.slice(0, limit).map((a) => {
			const target = a.userId !== undefined ? `u:${a.userId}` : `c:${a.senderChatId ?? "?"}`;
			const snippet = a.rawText ? ` | "${truncate(a.rawText.replace(/\s+/g, " "), 80)}"` : "";
			return `[${easternTime(a.at)}] ${a.kind} score=${a.score} (${a.rules.join(",") || "none"}) ${target} topic=${a.topic}${a.edited ? " edited" : ""}${snippet}`;
		});
		await ctx.tg.sendDM(dmChatId, truncate(lines.join("\n"), MAX_TELEGRAM_TEXT));
		return;
	}

	if (cmd === "guardtest") {
		if (!arg) {
			await ctx.tg.sendDM(dmChatId, "Usage: /guardtest <message text>");
			return;
		}
		const [adminCache, chatCache] = await Promise.all([
			getAdminCache(ctx),
			getChatCache(ctx),
		]);
		const fakeMsg: GuardMessage = {
			message_id: 0,
			date: ctx.now,
			chat: { id: ctx.chatId, type: "supergroup", title: chatCache.title, ...(chatCache.username ? { username: chatCache.username } : {}) },
			from: { id: 999999999999, first_name: "TestUser" },
			text: arg,
		};
		const verdict = evaluateMessage(fakeMsg, {
			chatId: ctx.chatId,
			groupTitle: chatCache.title,
			...(chatCache.username ? { groupUsername: chatCache.username } : {}),
			admins: adminCache?.admins ?? [],
			allowHosts: ctx.allowHosts,
			allowTgHandles: ctx.allowTgHandles,
			allowChannelIds: ctx.allowChannelIds,
			allowBotIds: ctx.allowBotIds,
			allowUserIds: new Set(),
			minBanScore: ctx.minBanScore,
			alertScore: ctx.alertScore,
			casMode: ctx.casMode,
			casListed: false,
			edited: false,
		});
		const lines = [
			`Action: ${verdict.action}`,
			`Score: ${verdict.score}`,
			`Rules: ${verdict.rules.length ? verdict.rules.join(", ") : "none"}`,
			`URLs: ${verdict.norm.urls.length ? truncate(verdict.norm.urls.map((u) => u.raw).join(", "), 500) : "none"}`,
			`Folded: ${truncate(verdict.norm.views.folded, MAX_SNIPPET)}`,
		];
		await ctx.tg.sendDM(dmChatId, truncate(lines.join("\n"), MAX_TELEGRAM_TEXT));
	}
}
