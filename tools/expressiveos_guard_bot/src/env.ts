// What the Worker gets from cloudflare.config.ts, plus persisted R2 record types and small helpers.

/** The part of an R2 bucket the bot uses. */
export interface Bucket {
	get(key: string): Promise<{ text(): Promise<string> } | null>;
	put(key: string, value: string): Promise<unknown>;
	delete?(key: string): Promise<unknown>;
}

export type CasMode = "off" | "alert" | "ban";
export type RuntimeMode = "live" | "dry";

export interface BotEnv {
	STATE: Bucket;
	CHAT_ID: string;
	LOG_CHAT_ID?: string;
	ALLOW_HOSTS?: string;
	ALLOW_TG_HANDLES?: string;
	ALLOW_CHANNEL_IDS?: string;
	ALLOW_BOT_IDS?: string;
	MIN_BAN_SCORE?: string;
	ALERT_SCORE?: string;
	CAS_MODE?: string;
	DRY_RUN?: string;
	TELEGRAM_BOT_TOKEN: string;
	TELEGRAM_WEBHOOK_SECRET: string;
}

export interface AdminRecord {
	id: number;
	name: string;
	username?: string;
}

export interface AdminCache {
	fetchedAt: number;
	admins: AdminRecord[];
}

export interface ChatCache {
	fetchedAt: number;
	title: string;
	username?: string;
}

export interface CasCache {
	checkedAt: number;
	listed: boolean;
	offenses?: number;
	alertedAt?: number;
}

export interface GuardConfig {
	mode?: RuntimeMode;
}

export interface ActionRecord {
	id: string;
	kind: "ban" | "alert" | "cas_join" | "cas_msg" | "dry_ban";
	userId?: number;
	senderChatId?: number;
	name: string;
	username?: string;
	topic: number;
	messageId?: number;
	edited: boolean;
	score: number;
	rules: string[];
	rawText: string;
	foldedText: string;
	urls: string[];
	note?: string;
	at: number;
}

export async function getJSON<T>(bucket: Bucket, key: string): Promise<T | null> {
	const obj = await bucket.get(key);
	return obj ? (JSON.parse(await obj.text()) as T) : null;
}

export function putJSON(bucket: Bucket, key: string, value: unknown): Promise<unknown> {
	return bucket.put(key, JSON.stringify(value));
}

export function deleteKey(bucket: Bucket, key: string): Promise<unknown> {
	return bucket.delete ? bucket.delete(key) : Promise.resolve();
}

/** Constant-time string comparison, for webhook secrets. */
export function sameSecret(a: string, b: string): boolean {
	if (!a || !b || a.length !== b.length) return false;
	let diff = 0;
	for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
	return diff === 0;
}

export function parseCsv(value = ""): string[] {
	return value
		.split(",")
		.map((part) => part.trim().toLowerCase())
		.filter((part) => part.length > 0);
}

export function parseIdSet(value = ""): Set<number> {
	const ids = new Set<number>();
	for (const raw of value.split(",")) {
		const trimmed = raw.trim();
		if (!/^-?\d+$/.test(trimmed)) continue;
		const parsed = Number(trimmed);
		if (Number.isSafeInteger(parsed)) ids.add(parsed);
	}
	return ids;
}
