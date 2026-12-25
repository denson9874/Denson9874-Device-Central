// Thin clients for Telegram Bot API and Combot Anti-Spam (CAS). Errors never include the bot token.

export class ApiError extends Error {
	status: number;
	constructor(message: string, status: number) {
		super(message);
		this.name = "ApiError";
		this.status = status;
	}
}

export interface TelegramUser {
	id: number;
	is_bot?: boolean;
	first_name?: string;
	last_name?: string;
	username?: string;
}

export interface TelegramChat {
	id: number;
	type?: string;
	title?: string;
	username?: string;
}

export interface TelegramChatMember {
	status: string;
	user: TelegramUser;
	can_restrict_members?: boolean;
	can_delete_messages?: boolean;
}

export interface CasResult {
	ok: boolean;
	listed: boolean;
	offenses?: number;
}

export class Telegram {
	#token: string;
	#fetch?: typeof fetch;

	constructor(token: string, fetchImpl?: typeof fetch) {
		this.#token = token;
		this.#fetch = fetchImpl;
	}

	#redact(text: string): string {
		return this.#token ? text.split(this.#token).join("[REDACTED]") : text;
	}

	async call<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
		const fetchFn = this.#fetch ?? globalThis.fetch;
		let res: Response;
		try {
			res = await fetchFn(`https://api.telegram.org/bot${this.#token}/${method}`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify(params),
			});
		} catch (err) {
			const msg = err instanceof Error ? err.message : String(err);
			throw new ApiError(`Telegram ${method}: ${this.#redact(msg)}`, 0);
		}
		const data = (await res.json().catch(() => ({}))) as {
			ok?: boolean;
			result?: T;
			description?: string;
			error_code?: number;
		};
		if (!res.ok || !data.ok) {
			const desc = data.description ? this.#redact(data.description) : String(res.status);
			throw new ApiError(`Telegram ${method}: ${desc}`, data.error_code ?? res.status);
		}
		return data.result as T;
	}

	/** Best-effort delete: returns false on 400/403 (already deleted or missing rights), throws on 5xx/network. */
	async deleteMessage(chatId: number, messageId: number): Promise<boolean> {
		try {
			await this.call("deleteMessage", { chat_id: chatId, message_id: messageId });
			return true;
		} catch (err) {
			if (err instanceof ApiError && (err.status === 400 || err.status === 403)) return false;
			throw err;
		}
	}

	/** Permanently bans a user and revokes their recent messages; returns { ok: false, error } on 400/403. */
	async banAndPurge(chatId: number, userId: number): Promise<{ ok: boolean; error?: string }> {
		try {
			await this.call("banChatMember", { chat_id: chatId, user_id: userId, revoke_messages: true });
			return { ok: true };
		} catch (err) {
			if (err instanceof ApiError && (err.status === 400 || err.status === 403)) {
				return { ok: false, error: err.message };
			}
			throw err;
		}
	}

	/** Bans a channel posting via sender_chat; returns { ok: false, error } on 400/403. */
	async banSenderChat(chatId: number, senderChatId: number): Promise<{ ok: boolean; error?: string }> {
		try {
			await this.call("banChatSenderChat", { chat_id: chatId, sender_chat_id: senderChatId });
			return { ok: true };
		} catch (err) {
			if (err instanceof ApiError && (err.status === 400 || err.status === 403)) {
				return { ok: false, error: err.message };
			}
			throw err;
		}
	}

	/** Unbans a banned member; returns false on 400/403. */
	async unbanMember(chatId: number, userId: number): Promise<boolean> {
		try {
			await this.call("unbanChatMember", { chat_id: chatId, user_id: userId, only_if_banned: true });
			return true;
		} catch (err) {
			if (err instanceof ApiError && (err.status === 400 || err.status === 403)) return false;
			throw err;
		}
	}

	getChat(chatId: number): Promise<TelegramChat> {
		return this.call<TelegramChat>("getChat", { chat_id: chatId });
	}

	getChatAdministrators(chatId: number): Promise<TelegramChatMember[]> {
		return this.call<TelegramChatMember[]>("getChatAdministrators", { chat_id: chatId });
	}

	getChatMember(chatId: number, userId: number): Promise<TelegramChatMember> {
		return this.call<TelegramChatMember>("getChatMember", { chat_id: chatId, user_id: userId });
	}

	async sendLog(chatId: number, text: string, replyMarkup?: Record<string, unknown>): Promise<number> {
		const sent = await this.call<{ message_id: number }>("sendMessage", {
			chat_id: chatId,
			text,
			link_preview_options: { is_disabled: true },
			...(replyMarkup ? { reply_markup: replyMarkup } : {}),
		});
		return sent.message_id;
	}

	async sendDM(chatId: number, text: string): Promise<number> {
		const sent = await this.call<{ message_id: number }>("sendMessage", {
			chat_id: chatId,
			text,
			link_preview_options: { is_disabled: true },
		});
		return sent.message_id;
	}

	answerCallback(id: string, text: string, showAlert = false): Promise<boolean> {
		return this.call<boolean>("answerCallbackQuery", {
			callback_query_id: id,
			text,
			show_alert: showAlert,
		});
	}

	editMessageText(chatId: number, messageId: number, text: string): Promise<unknown> {
		return this.call("editMessageText", {
			chat_id: chatId,
			message_id: messageId,
			text,
			link_preview_options: { is_disabled: true },
		});
	}
}

/** Queries Combot Anti-Spam with a 3s timeout; always fails open on errors/timeouts. */
export async function checkCas(userId: number, fetchImpl: typeof fetch = globalThis.fetch): Promise<CasResult> {
	try {
		const res = await fetchImpl(`https://api.cas.chat/check?user_id=${encodeURIComponent(String(userId))}`, {
			signal: AbortSignal.timeout(3000),
		});
		if (!res.ok) return { ok: false, listed: false };
		const data = (await res.json()) as { ok?: boolean; result?: { offenses?: number } };
		if (data && data.ok === true) {
			return {
				ok: true,
				listed: true,
				...(typeof data.result?.offenses === "number" ? { offenses: data.result.offenses } : {}),
			};
		}
		if (data && data.ok === false) return { ok: true, listed: false };
		return { ok: false, listed: false };
	} catch {
		return { ok: false, listed: false };
	}
}
