// Offline test harness: in-memory R2 bucket, mocked Telegram + CAS fetch, and update builders.

import type { BotEnv, Bucket, CasMode } from "../src/env.ts";
import worker from "../src/index.ts";

export const CHAT = -1004427242312;
export const LOG_CHAT = -1009990000001;
export const NEWS_CHANNEL = -1004337009139;
export const ADMIN_ID = 777;
export const BOT_ID = 123;
export const ROSE_ID = 609517172;

export const DEFAULT_ALLOW_HOSTS =
	"github.com,raw.githubusercontent.com,gist.github.com,xdaforums.com,forum.xda-developers.com,sourceforge.net,pastebin.com,paste.rs,dpaste.com,del.dog,hastebin.com,termbin.com,ghostbin.com,gitlab.com,expressiveos.org,daryldenson-apps.workers.dev";

export class MemoryBucket implements Bucket {
	data = new Map<string, string>();
	async get(key: string) {
		const v = this.data.get(key);
		return v === undefined ? null : { text: async () => v };
	}
	async put(key: string, value: string) {
		this.data.set(key, value);
	}
	async delete(key: string) {
		this.data.delete(key);
	}
}

export function makeEnv(overrides: Partial<BotEnv> = {}): BotEnv {
	return {
		STATE: overrides.STATE ?? new MemoryBucket(),
		CHAT_ID: String(CHAT),
		LOG_CHAT_ID: String(LOG_CHAT),
		ALLOW_HOSTS: DEFAULT_ALLOW_HOSTS,
		ALLOW_TG_HANDLES: "expressivegroup,expressivelauncherfeedback",
		ALLOW_CHANNEL_IDS: String(NEWS_CHANNEL),
		ALLOW_BOT_IDS: "",
		MIN_BAN_SCORE: "100",
		ALERT_SCORE: "60",
		CAS_MODE: "alert",
		DRY_RUN: "false",
		TELEGRAM_BOT_TOKEN: `${BOT_ID}:token`,
		TELEGRAM_WEBHOOK_SECRET: "tg-secret",
		...overrides,
	};
}

export interface Call {
	method: string;
	url: string;
	body: any;
}

export interface MockAdmin {
	id: number;
	first_name: string;
	last_name?: string;
	username?: string;
	is_bot?: boolean;
	status: string;
	can_restrict_members?: boolean;
	can_delete_messages?: boolean;
}

export class World {
	calls: Call[] = [];
	admins = new Map<number, MockAdmin>([
		[ADMIN_ID, { id: ADMIN_ID, first_name: "Daryl", last_name: "Denson", username: "denson9874", status: "creator", can_restrict_members: true, can_delete_messages: true }],
		[BOT_ID, { id: BOT_ID, first_name: "ExpressiveGuardBot", username: "expressive_guard_bot", is_bot: true, status: "administrator", can_restrict_members: true, can_delete_messages: true }],
		[ROSE_ID, { id: ROSE_ID, first_name: "Miss Rose", username: "MissRose_bot", is_bot: true, status: "administrator", can_restrict_members: true, can_delete_messages: true }],
	]);
	casListed = new Set<number>();
	casOffenses = new Map<number, number>();
	groupTitle = "Expressive Group Chat";
	groupUsername = "ExpressiveLauncherFeedback";
	failAdmins = false;
	deleteStatus = 200;
	banStatus = 200;
	casStatus = 200;
	casThrow = false;
	botCanRestrict = true;
	botCanDelete = true;
	failing = new Set<string>();
	nextMessage = 9000;
	bucket = new MemoryBucket();
	env: BotEnv;
	#realFetch = globalThis.fetch;
	#installed = false;

	constructor(overrides: Partial<BotEnv> = {}) {
		this.env = makeEnv({ STATE: this.bucket, ...overrides });
		this.install();
	}

	install(): this {
		if (this.#installed) return this;
		this.#installed = true;
		globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
			if (input instanceof Request) {
				return this.#handle(input.url, input.method, await input.text());
			}
			return this.#handle(String(input), init?.method ?? "GET", init?.body);
		}) as typeof fetch;
		return this;
	}

	restore(): void {
		if (!this.#installed) return;
		this.#installed = false;
		globalThis.fetch = this.#realFetch;
	}

	uninstall(): void {
		this.restore();
	}

	setCasMode(mode: CasMode): void {
		this.env.CAS_MODE = mode;
	}

	tgCalls(method?: string): Call[] {
		return this.calls.filter((c) => c.url.includes("api.telegram.org/bot") && (!method || c.url.endsWith(`/${method}`)));
	}

	get casCalls(): Call[] {
		return this.calls.filter((c) => c.url.startsWith("https://api.cas.chat/"));
	}

	send(update: Record<string, unknown>, secret = "tg-secret", id?: number): Promise<Response> {
		return worker.fetch(telegramRequest(update, secret, id), this.env);
	}

	#json(value: unknown, status = 200): Response {
		return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
	}

	async #handle(url: string, method: string, raw: unknown): Promise<Response> {
		let body: any = raw;
		if (typeof body === "string") {
			try {
				body = JSON.parse(body);
			} catch {}
		}
		this.calls.push({ method, url, body });

		const tg = /^https:\/\/api\.telegram\.org\/bot[^/]+\/(\w+)$/.exec(url);
		if (tg) {
			const name = tg[1];
			if (this.failing.has(name)) return this.#json({ ok: false, error_code: 500, description: "Internal" }, 500);

			if (name === "getMe") {
				return this.#json({ ok: true, result: { id: BOT_ID, is_bot: true, first_name: "ExpressiveGuardBot", username: "expressive_guard_bot" } });
			}
			if (name === "getChat") {
				return this.#json({
					ok: true,
					result: { id: body.chat_id, type: "supergroup", title: this.groupTitle, username: this.groupUsername },
				});
			}
			if (name === "getChatAdministrators") {
				if (this.failAdmins) return this.#json({ ok: false, error_code: 500, description: "Internal" }, 500);
				const list = [...this.admins.values()].map((a) => ({
					status: a.status,
					can_restrict_members: a.can_restrict_members,
					can_delete_messages: a.can_delete_messages,
					user: {
						id: a.id,
						is_bot: a.is_bot ?? false,
						first_name: a.first_name,
						...(a.last_name ? { last_name: a.last_name } : {}),
						...(a.username ? { username: a.username } : {}),
					},
				}));
				return this.#json({ ok: true, result: list });
			}
			if (name === "getChatMember") {
				const uid = Number(body.user_id);
				if (uid === BOT_ID) {
					return this.#json({
						ok: true,
						result: {
							status: "administrator",
							can_restrict_members: this.botCanRestrict,
							can_delete_messages: this.botCanDelete,
							user: { id: BOT_ID, is_bot: true, first_name: "ExpressiveGuardBot", username: "expressive_guard_bot" },
						},
					});
				}
				const admin = this.admins.get(uid);
				if (admin) {
					return this.#json({
						ok: true,
						result: {
							status: admin.status,
							can_restrict_members: admin.can_restrict_members,
							can_delete_messages: admin.can_delete_messages,
							user: {
								id: admin.id,
								is_bot: admin.is_bot ?? false,
								first_name: admin.first_name,
								...(admin.last_name ? { last_name: admin.last_name } : {}),
								...(admin.username ? { username: admin.username } : {}),
							},
						},
					});
				}
				return this.#json({
					ok: true,
					result: { status: "member", user: { id: uid, is_bot: false, first_name: "Member" } },
				});
			}
			if (name === "deleteMessage") {
				if (this.deleteStatus !== 200) {
					return this.#json(
						{
							ok: false,
							error_code: this.deleteStatus,
							description: this.deleteStatus === 400 ? "Bad Request: message to delete not found" : "Error",
						},
						this.deleteStatus,
					);
				}
				return this.#json({ ok: true, result: true });
			}
			if (name === "banChatMember" || name === "banChatSenderChat") {
				if (this.banStatus !== 200) {
					return this.#json(
						{ ok: false, error_code: this.banStatus, description: this.banStatus === 403 ? "Forbidden: not enough rights" : "Error" },
						this.banStatus,
					);
				}
				return this.#json({ ok: true, result: true });
			}
			if (name === "unbanChatMember") {
				return this.#json({ ok: true, result: true });
			}
			if (name === "sendMessage") {
				return this.#json({ ok: true, result: { message_id: this.nextMessage++ } });
			}
			if (name === "editMessageText" || name === "answerCallbackQuery") {
				return this.#json({ ok: true, result: true });
			}
			return this.#json({ ok: true, result: true });
		}

		const cas = /^https:\/\/api\.cas\.chat\/check\?user_id=(-?\d+)$/.exec(url);
		if (cas) {
			if (this.casThrow) throw new Error("CAS network error");
			if (this.casStatus !== 200) return this.#json({ ok: false, description: "CAS error" }, this.casStatus);
			const uid = Number(cas[1]);
			if (this.casListed.has(uid)) {
				return this.#json({ ok: true, result: { offenses: this.casOffenses.get(uid) ?? 1 } });
			}
			return this.#json({ ok: false, description: "Record not found." });
		}

		return this.#json({ message: `unexpected ${method} ${url}` }, 599);
	}
}

let updateId = 1;

export function telegramRequest(update: Record<string, unknown>, secret = "tg-secret", id = updateId++): Request {
	return new Request("https://bot.example/telegram", {
		method: "POST",
		headers: { "X-Telegram-Bot-Api-Secret-Token": secret, "Content-Type": "application/json" },
		body: JSON.stringify({ update_id: id, ...update }),
	});
}

let messageId = 100;

export function post(topic: number, fields: Record<string, unknown> = {}): Record<string, any> {
	return {
		message_id: messageId++,
		date: Date.UTC(2026, 11, 25, 17, 0) / 1000,
		chat: { id: CHAT, type: "supergroup", title: "Expressive Group Chat", username: "ExpressiveLauncherFeedback" },
		from: { id: 42, first_name: "RandomUser", username: "randomuser" },
		...(topic > 1 ? { is_topic_message: true, message_thread_id: topic } : {}),
		...fields,
	};
}
