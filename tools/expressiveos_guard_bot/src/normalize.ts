// Pure TypeScript dual-view Unicode normalizer, URL/handle extractor, and message feature builder.

export interface TelegramEntity {
	type: string;
	offset?: number;
	length?: number;
	url?: string;
}

export interface InlineButton {
	text?: string;
	url?: string;
	web_app?: { url?: string };
	login_url?: { url?: string };
}

export interface ExternalReplyChat {
	id?: number;
	type?: string;
	title?: string;
	username?: string;
}

export interface GuardMessage {
	message_id: number;
	date: number;
	chat: { id: number; type?: string; title?: string; username?: string };
	from?: { id: number; is_bot?: boolean; first_name?: string; last_name?: string; username?: string };
	sender_chat?: { id: number; type?: string; title?: string; username?: string };
	message_thread_id?: number;
	is_topic_message?: boolean;
	reply_to_message?: GuardMessage;
	quote?: { text?: string; entities?: TelegramEntity[] };
	external_reply?: {
		chat?: ExternalReplyChat;
		origin?: { type?: string; chat?: ExternalReplyChat; sender_chat?: ExternalReplyChat };
		message_id?: number;
		link_preview_options?: { url?: string };
	};
	via_bot?: { id: number; is_bot?: boolean; first_name?: string; username?: string };
	reply_markup?: { inline_keyboard?: InlineButton[][] };
	link_preview_options?: { url?: string; is_disabled?: boolean };
	text?: string;
	caption?: string;
	entities?: TelegramEntity[];
	caption_entities?: TelegramEntity[];
}

export interface TextViews {
	raw: string;
	native: string;
	nativeZwnjSpaced: string;
	latinFolded: string;
	folded: string;
	zeroWidthStripped: boolean;
	hasMixedScriptToken: boolean;
}

export interface ExtractedUrl {
	raw: string;
	host: string;
	path: string;
	isAllowed: boolean;
	isShortener: boolean;
	isTelegramMiniApp: boolean;
	isTelegramInvite: boolean;
	isTelegramBot: boolean;
	isWhatsApp: boolean;
	tgHandle?: string;
}

export interface NormalizedMessage {
	views: TextViews;
	urls: ExtractedUrl[];
	hasButtonPayload: boolean;
	hasWebApp: boolean;
	hasNonAllowlistedButton: boolean;
	hasNonAllowlistedUrl: boolean;
	hasNonAllowlistedViaBot: boolean;
	hasNonAllowlistedExternalReply: boolean;
	hasNonAllowlistedTelegramHandle: boolean;
	buttonTexts: string[];
	senderNameFolded: string;
	senderNameNative: string;
}

const ZERO_WIDTH_RE =
	/[\u200B\u200D\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF\u00AD\u034F\u061C\u180E\uFE00-\uFE0F]/g;
const LATIN_ZWNJ_RE = /[a-zA-Z0-9]\u200C|\u200C[a-zA-Z0-9]/;
const ARABIC_MARKS_RE = /[\u0640\u064B-\u065F\u0670]/g;
const SINGLE_QUOTE_RE = /[\u2018\u2019\u201A\u201B]/g;
const DOUBLE_QUOTE_RE = /[\u201C\u201D\u201E\u201F]/g;
const LATIN_DIACRITIC_RE = /([a-z\u00C0-\u024F\u1E00-\u1EFF][\u0323]*)[\u0300-\u036F]+/g;

const UPPER_GREEK_HOMOGLYPHS: Record<string, string> = {
	"\u0391": "a",
	"\u0392": "b",
	"\u0395": "e",
	"\u0396": "z",
	"\u0397": "h",
	"\u0399": "i",
	"\u039A": "k",
	"\u039C": "m",
	"\u039D": "n",
	"\u039F": "o",
	"\u03A1": "p",
	"\u03A4": "t",
	"\u03A5": "y",
	"\u03A7": "x",
};
const UPPER_GREEK_RE = /[\u0391\u0392\u0395\u0396\u0397\u0399\u039A\u039C\u039D\u039F\u03A1\u03A4\u03A5\u03A7]/;

const HOMOGLYPHS: Record<string, string> = {
	// Cyrillic lowercase lookalikes (NFKC + lowercase already ran)
	"\u0430": "a",
	"\u0432": "b",
	"\u0441": "c",
	"\u0435": "e",
	"\u0451": "e",
	"\u0454": "e",
	"\u0456": "i",
	"\u0457": "i",
	"\u0458": "j",
	"\u043A": "k",
	"\u043C": "m",
	"\u043D": "h",
	"\u043E": "o",
	"\u0440": "p",
	"\u0442": "t",
	"\u0443": "y",
	"\u0445": "x",
	"\u0455": "s",
	"\u04BB": "h",
	"\u04C0": "l",
	"\u04CF": "l",
	"\u04D5": "ae",
	"\u0501": "d",
	"\u051B": "q",
	"\u051D": "w",
	// Greek lowercase lookalikes
	"\u03B1": "a",
	"\u03B2": "b",
	"\u03B5": "e",
	"\u03B6": "z",
	"\u03B7": "n",
	"\u03B9": "i",
	"\u03BA": "k",
	"\u03BC": "m",
	"\u03BD": "v",
	"\u03BF": "o",
	"\u03C1": "p",
	"\u03C2": "c",
	"\u03C4": "t",
	"\u03C5": "u",
	"\u03C7": "x",
	"\u03C9": "w",
	"\u03F2": "c",
	"\u03F3": "j",
	// Latin / IPA / small-caps / Armenian confusables surviving NFKC
	"\u0131": "i",
	"\u0237": "j",
	"\u0142": "l",
	"\u0111": "d",
	"\u00F0": "d",
	"\u00F8": "o",
	"\u00DF": "ss",
	"\u00E6": "ae",
	"\u0153": "oe",
	"\u0251": "a",
	"\u0261": "g",
	"\u026A": "i",
	"\u0274": "n",
	"\u0280": "r",
	"\u028F": "y",
	"\u0299": "b",
	"\u029C": "h",
	"\u029F": "l",
	"\u1D00": "a",
	"\u1D04": "c",
	"\u1D05": "d",
	"\u1D07": "e",
	"\u1D0A": "j",
	"\u1D0B": "k",
	"\u1D0D": "m",
	"\u1D0F": "o",
	"\u1D18": "p",
	"\u1D1B": "t",
	"\u1D1C": "u",
	"\u1D20": "v",
	"\u1D21": "w",
	"\u1D22": "z",
	"\u0570": "h",
	"\u0578": "n",
	"\u057D": "u",
	"\u0585": "o",
	// Unicode dashes
	"\u2010": "-",
	"\u2011": "-",
	"\u2012": "-",
	"\u2013": "-",
	"\u2014": "-",
	"\u2212": "-",
};

const SHORTENERS = new Set([
	"bit.ly",
	"tinyurl.com",
	"t.co",
	"is.gd",
	"cutt.ly",
	"rb.gy",
	"shorturl.at",
	"rebrand.ly",
	"tiny.cc",
	"ow.ly",
	"v.gd",
	"clck.ru",
]);

const TG_HOSTS = new Set(["t.me", "telegram.me", "telegram.dog"]);
const WHATSAPP_HOSTS = new Set(["wa.me", "whatsapp.com"]);
const TG_RESERVED_SEGMENTS = new Set([
	"c",
	"iv",
	"addstickers",
	"addemoji",
	"addlist",
	"addtheme",
	"setlanguage",
	"proxy",
	"socks",
	"share",
	"login",
	"confirm",
	"bg",
	"boost",
	"giftcode",
	"nft",
]);

const HTTP_URL_RE = /https?:\/\/[^\s<>()]+(?:\([^\s<>()]*\)[^\s<>()]*)*/gi;
const SCHEMELESS_URL_RE =
	/(?:^|[\s(\[<"'])((?:[a-z0-9_-]+\.(?:t\.me|telegram\.me|telegram\.dog)(?:\/[^\s<>()]*)?|(?:t\.me|telegram\.me|telegram\.dog|wa\.me|chat\.whatsapp\.com|bit\.ly|tinyurl\.com|t\.co|is\.gd|cutt\.ly|rb\.gy|shorturl\.at|rebrand\.ly|tiny\.cc|ow\.ly|v\.gd|clck\.ru)\/[^\s<>()]+))/gi;

const MATCH_TERM_CACHE = new Map<string, RegExp>();

function cleanBase(text: string): string {
	return text
		.replace(ARABIC_MARKS_RE, "")
		.normalize("NFKC")
		.toLowerCase()
		.replace(SINGLE_QUOTE_RE, "'")
		.replace(DOUBLE_QUOTE_RE, '"')
		.replace(/\s+/g, " ")
		.trim();
}

function foldChars(text: string, table: Record<string, string>): string {
	let out = "";
	let skipCombining = false;
	for (const ch of text) {
		if (skipCombining && /[\u0300-\u036F]/.test(ch)) {
			continue;
		}
		const mapped = table[ch];
		if (mapped !== undefined) {
			out += mapped;
			skipCombining = true;
		} else {
			out += ch;
			skipCombining = false;
		}
	}
	return out;
}

export function foldWithOffsetMap(text: string): { text: string; starts: number[]; ends: number[] } {
	let out = "";
	const starts: number[] = [];
	const ends: number[] = [];
	let srcPos = 0;
	let skipCombining = false;
	for (const ch of text) {
		const srcStart = srcPos;
		const srcEnd = srcPos + ch.length;
		srcPos = srcEnd;
		if (skipCombining && /[\u0300-\u036F]/.test(ch)) {
			if (ends.length > 0) ends[ends.length - 1] = srcEnd;
			continue;
		}
		const stripped = ch.normalize("NFD").replace(LATIN_DIACRITIC_RE, "$1").normalize("NFC");
		const mapped = HOMOGLYPHS[stripped];
		if (mapped !== undefined) {
			for (let i = 0; i < mapped.length; i++) {
				starts.push(srcStart);
				ends.push(srcEnd);
			}
			out += mapped;
			skipCombining = true;
		} else {
			for (let i = 0; i < stripped.length; i++) {
				starts.push(srcStart);
				ends.push(srcEnd);
			}
			out += stripped;
			skipCombining = false;
		}
	}
	return { text: out, starts, ends };
}

function detectMixedScriptToken(nativeText: string): boolean {
	for (const token of nativeText.split(/[^\p{L}\p{M}]+/u)) {
		if (!token) continue;
		const hasLatin = /\p{Script=Latin}/u.test(token);
		if (!hasLatin) continue;
		if (/\p{Script=Cyrillic}/u.test(token) || /\p{Script=Greek}/u.test(token)) {
			return true;
		}
	}
	return false;
}

export function normalizeText(raw: string): TextViews {
	const input = raw ?? "";
	const strippedInvisibles = input.replace(ZERO_WIDTH_RE, "");
	const zeroWidthStripped = strippedInvisibles.length !== input.length || LATIN_ZWNJ_RE.test(strippedInvisibles);

	const rawNoZwnj = strippedInvisibles.replace(/\u200C/g, "");
	const native = cleanBase(rawNoZwnj);
	const nativeZwnjSpaced = cleanBase(strippedInvisibles.replace(/\u200C/g, " "));
	const latinFolded = native.normalize("NFD").replace(LATIN_DIACRITIC_RE, "$1").normalize("NFC");
	// Map uppercase Greek confusables before lowercasing so Ν/Η/Υ do not collapse to ν/η/υ in folded.
	const nfkcNoZwnj = rawNoZwnj.replace(ARABIC_MARKS_RE, "").normalize("NFKC");
	const upperGreekLatinFolded = UPPER_GREEK_RE.test(nfkcNoZwnj)
		? cleanBase(foldChars(nfkcNoZwnj, UPPER_GREEK_HOMOGLYPHS))
				.normalize("NFD")
				.replace(LATIN_DIACRITIC_RE, "$1")
				.normalize("NFC")
		: latinFolded;
	const folded = foldChars(upperGreekLatinFolded, HOMOGLYPHS);
	const hasMixedScriptToken = detectMixedScriptToken(native);

	return {
		raw: input,
		native,
		nativeZwnjSpaced,
		latinFolded,
		folded,
		zeroWidthStripped,
		hasMixedScriptToken,
	};
}

export function isAllowedHost(host: string, allowHosts: ReadonlySet<string>): boolean {
	const normalized = host.trim().toLowerCase().replace(/\.+$/, "");
	if (!normalized) return false;
	for (const rawAllowed of allowHosts) {
		const allowed = rawAllowed.trim().toLowerCase().replace(/\.+$/, "");
		if (!allowed) continue;
		if (normalized === allowed || normalized.endsWith(`.${allowed}`)) {
			return true;
		}
	}
	return false;
}

function trimTrailingPunctuation(raw: string): string {
	let out = raw.trim();
	while (out.length > 0) {
		const last = out[out.length - 1];
		if (last === "." || last === "," || last === ";" || last === ":" || last === "!" || last === "?" || last === "'" || last === '"' || last === "]" || last === ">") {
			out = out.slice(0, -1);
			continue;
		}
		if (last === ")") {
			const opens = (out.match(/\(/g) ?? []).length;
			const closes = (out.match(/\)/g) ?? []).length;
			if (closes > opens) {
				out = out.slice(0, -1);
				continue;
			}
		}
		break;
	}
	return out;
}

function parseCandidateUrl(
	rawCandidate: string,
	allowHosts: ReadonlySet<string>,
	allowTgHandles: ReadonlySet<string>,
): { entry: ExtractedUrl; dedupeKey: string } | null {
	const raw = rawCandidate.replace(ZERO_WIDTH_RE, "").replace(/\u200C/g, "").normalize("NFKC").trim();
	if (!raw) return null;

	const hasScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw);
	let parsed: URL;
	try {
		parsed = new URL(hasScheme ? raw : `https://${raw}`);
	} catch {
		return null;
	}

	if (parsed.protocol === "tg:") {
		const action = parsed.hostname.toLowerCase();
		if (action === "join") {
			const invite = parsed.searchParams.get("invite") ?? "";
			const path = invite ? `/+${invite}` : "/+";
			return {
				entry: {
					raw,
					host: "t.me",
					path,
					isAllowed: isAllowedHost("t.me", allowHosts),
					isShortener: false,
					isTelegramMiniApp: false,
					isTelegramInvite: true,
					isTelegramBot: false,
					isWhatsApp: false,
				},
				dedupeKey: `tg://join?invite=${invite}`,
			};
		}
		if (action === "resolve") {
			const domain = (parsed.searchParams.get("domain") ?? "").replace(/^@/, "").toLowerCase();
			if (!domain) return null;
			const hasStart = parsed.searchParams.has("start");
			const hasStartApp = parsed.searchParams.has("startapp");
			const isTelegramBot = domain.endsWith("bot") || hasStart || hasStartApp;
			const isTelegramMiniApp = hasStartApp;
			const isAllowed =
				!hasStart && !hasStartApp && !isTelegramMiniApp && (isAllowedHost("t.me", allowHosts) || allowTgHandles.has(domain));
			return {
				entry: {
					raw,
					host: "t.me",
					path: `/${domain}`,
					isAllowed,
					isShortener: false,
					isTelegramMiniApp,
					isTelegramInvite: false,
					isTelegramBot,
					isWhatsApp: false,
					tgHandle: domain,
				},
				dedupeKey: parsed.href.toLowerCase(),
			};
		}
		return null;
	}

	if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
		return null;
	}

	const host = parsed.hostname.toLowerCase().replace(/\.+$/, "");
	if (!host) return null;

	const path = parsed.pathname || "/";
	const isShortener = isAllowedHost(host, SHORTENERS);
	const isWhatsApp = isAllowedHost(host, WHATSAPP_HOSTS);

	const normalizedTgHost = host.startsWith("www.") && TG_HOSTS.has(host.slice(4)) ? host.slice(4) : host;
	let tgSubdomainHandle: string | undefined;
	const isExactTgHost = TG_HOSTS.has(normalizedTgHost);
	if (!isExactTgHost) {
		for (const tgRoot of TG_HOSTS) {
			if (host.endsWith(`.${tgRoot}`)) {
				const sub = host.slice(0, host.length - tgRoot.length - 1);
				if (sub && !sub.includes(".")) {
					tgSubdomainHandle = sub;
				}
				break;
			}
		}
	}

	let isTelegramInvite = false;
	let isTelegramMiniApp = false;
	let isTelegramBot = false;
	let hasTgStartParam = false;
	let tgHandle: string | undefined;

	if (isExactTgHost || tgSubdomainHandle !== undefined) {
		const segs = path.split("/").filter(Boolean);
		let restSegs: string[];

		if (tgSubdomainHandle !== undefined) {
			const candidate = tgSubdomainHandle.toLowerCase();
			if (!TG_RESERVED_SEGMENTS.has(candidate) && /^[a-z][a-z0-9_]{2,31}$/.test(candidate)) {
				tgHandle = candidate;
			}
			restSegs = segs;
		} else {
			const first = segs[0] ?? "";
			const firstLower = first.toLowerCase();
			if (first.startsWith("+") || firstLower === "joinchat") {
				isTelegramInvite = true;
				restSegs = [];
			} else {
				let handleSeg = first;
				restSegs = segs.slice(1);
				if (firstLower === "s" && segs[1]) {
					handleSeg = segs[1];
					restSegs = segs.slice(2);
				}
				const candidate = handleSeg.replace(/^@/, "").toLowerCase();
				if (candidate && !TG_RESERVED_SEGMENTS.has(candidate) && /^[a-z][a-z0-9_]{2,31}$/.test(candidate)) {
					tgHandle = candidate;
				}
			}
		}

		if (!isTelegramInvite) {
			const subLower = (restSegs[0] ?? "").toLowerCase();
			const hasStart = parsed.searchParams.has("start");
			const hasStartApp = parsed.searchParams.has("startapp");
			hasTgStartParam = hasStart || hasStartApp;
			const directMiniApp = Boolean(tgHandle?.endsWith("bot") && subLower && !/^\d+$/.test(subLower));
			isTelegramMiniApp = hasStartApp || subLower === "startapp" || directMiniApp;
			isTelegramBot = Boolean(tgHandle?.endsWith("bot")) || hasStart || isTelegramMiniApp;
		}
	}

	const isAllowed =
		!(isTelegramMiniApp || hasTgStartParam) &&
		(isAllowedHost(host, allowHosts) || Boolean(tgHandle && allowTgHandles.has(tgHandle)));

	return {
		entry: {
			raw,
			host,
			path,
			isAllowed,
			isShortener,
			isTelegramMiniApp,
			isTelegramInvite,
			isTelegramBot,
			isWhatsApp,
			...(tgHandle ? { tgHandle } : {}),
		},
		dedupeKey: parsed.href.toLowerCase(),
	};
}

function collectEntityUrls(text: string | undefined, entities: readonly TelegramEntity[] | undefined): string[] {
	if (!entities || entities.length === 0) return [];
	const out: string[] = [];
	for (const entity of entities) {
		if (entity.type === "text_link" && typeof entity.url === "string" && entity.url.trim()) {
			out.push(entity.url.trim());
		} else if (
			entity.type === "url" &&
			typeof text === "string" &&
			typeof entity.offset === "number" &&
			typeof entity.length === "number" &&
			entity.offset >= 0 &&
			entity.length > 0
		) {
			const sliced = trimTrailingPunctuation(text.slice(entity.offset, entity.offset + entity.length));
			if (sliced) out.push(sliced);
		}
	}
	return out;
}

function collectTextUrls(text: string | undefined): string[] {
	if (!text) return [];
	const out: string[] = [];
	const cleanedText = text.replace(ZERO_WIDTH_RE, "").replace(/\u200C/g, "").normalize("NFKC");
	for (const source of text === cleanedText ? [text] : [cleanedText, text]) {
		for (const match of source.matchAll(HTTP_URL_RE)) {
			const cleaned = trimTrailingPunctuation(match[0]);
			if (cleaned) out.push(cleaned);
		}
		for (const match of source.matchAll(SCHEMELESS_URL_RE)) {
			const cleaned = trimTrailingPunctuation(match[1]);
			if (cleaned) out.push(cleaned);
		}
	}
	return out;
}

function getExternalReplyChatId(msg: GuardMessage): number | undefined {
	return (
		msg.external_reply?.chat?.id ??
		msg.external_reply?.origin?.chat?.id ??
		msg.external_reply?.origin?.sender_chat?.id
	);
}

export function extractUrls(
	msg: GuardMessage,
	allowHosts: ReadonlySet<string>,
	allowTgHandles: ReadonlySet<string>,
	allowChannelIds?: ReadonlySet<number>,
): ExtractedUrl[] {
	const candidates: string[] = [];

	candidates.push(...collectEntityUrls(msg.text, msg.entities));
	candidates.push(...collectEntityUrls(msg.caption, msg.caption_entities));

	for (const row of msg.reply_markup?.inline_keyboard ?? []) {
		for (const btn of row) {
			if (btn.url) candidates.push(btn.url);
			if (btn.web_app?.url) candidates.push(btn.web_app.url);
			if (btn.login_url?.url) candidates.push(btn.login_url.url);
		}
	}

	if (msg.link_preview_options?.url) {
		candidates.push(msg.link_preview_options.url);
	}

	if (msg.external_reply?.link_preview_options?.url) {
		const extChatId = getExternalReplyChatId(msg);
		const isExemptExtChannel = extChatId !== undefined && Boolean(allowChannelIds?.has(extChatId));
		if (!isExemptExtChannel) {
			candidates.push(msg.external_reply.link_preview_options.url);
		}
	}

	candidates.push(...collectTextUrls(msg.text));
	candidates.push(...collectTextUrls(msg.caption));

	const seen = new Set<string>();
	const urls: ExtractedUrl[] = [];
	for (const raw of candidates) {
		const parsed = parseCandidateUrl(raw, allowHosts, allowTgHandles);
		if (!parsed || seen.has(parsed.dedupeKey)) continue;
		seen.add(parsed.dedupeKey);
		urls.push(parsed.entry);
	}
	return urls;
}

export function normalizeMessage(
	msg: GuardMessage,
	allowHosts: ReadonlySet<string>,
	allowTgHandles: ReadonlySet<string>,
	allowChannelIds: ReadonlySet<number>,
	adminBotIds: ReadonlySet<number>,
): NormalizedMessage {
	const bodyText = [msg.text, msg.caption].filter((s): s is string => typeof s === "string" && s.length > 0).join("\n");
	const views = normalizeText(bodyText);
	const urls = extractUrls(msg, allowHosts, allowTgHandles, allowChannelIds);

	const buttonTexts: string[] = [];
	let hasButtonPayload = false;
	let hasWebApp = false;
	let hasNonAllowlistedButton = false;

	for (const row of msg.reply_markup?.inline_keyboard ?? []) {
		for (const btn of row) {
			hasButtonPayload = true;
			if (typeof btn.text === "string" && btn.text.trim().length > 0) {
				buttonTexts.push(btn.text.trim());
			}
			if (btn.web_app) {
				hasWebApp = true;
				if (!btn.web_app.url) {
					hasNonAllowlistedButton = true;
				} else {
					const parsed = parseCandidateUrl(btn.web_app.url, allowHosts, allowTgHandles);
					if (!parsed || !parsed.entry.isAllowed) hasNonAllowlistedButton = true;
				}
			}
			for (const btnUrl of [btn.url, btn.login_url?.url]) {
				if (!btnUrl) continue;
				const parsed = parseCandidateUrl(btnUrl, allowHosts, allowTgHandles);
				if (!parsed || !parsed.entry.isAllowed) hasNonAllowlistedButton = true;
			}
		}
	}

	const hasNonAllowlistedUrl = urls.some((u) => !u.isAllowed);
	const hasNonAllowlistedViaBot = Boolean(msg.via_bot && !adminBotIds.has(msg.via_bot.id));

	let hasNonAllowlistedExternalReply = false;
	if (msg.external_reply) {
		const extChatId = getExternalReplyChatId(msg);
		hasNonAllowlistedExternalReply = extChatId === undefined || !allowChannelIds.has(extChatId);
	}

	const hasNonAllowlistedTelegramHandle = urls.some(
		(u) => u.tgHandle !== undefined && !allowTgHandles.has(u.tgHandle),
	);

	const rawSenderName = msg.from
		? [msg.from.first_name, msg.from.last_name].filter(Boolean).join(" ") || msg.from.username || ""
		: msg.sender_chat?.title ?? msg.sender_chat?.username ?? "";
	const senderViews = normalizeText(rawSenderName);

	return {
		views,
		urls,
		hasButtonPayload,
		hasWebApp,
		hasNonAllowlistedButton,
		hasNonAllowlistedUrl,
		hasNonAllowlistedViaBot,
		hasNonAllowlistedExternalReply,
		hasNonAllowlistedTelegramHandle,
		buttonTexts,
		senderNameFolded: senderViews.folded,
		senderNameNative: senderViews.native,
	};
}

export function matchTerm(text: string, term: string, cjk?: boolean): boolean {
	if (!text || !term) return false;
	const trimmed = term.trim();
	if (!trimmed) return false;

	if (cjk === true) {
		return text.toLowerCase().includes(trimmed.toLowerCase());
	}

	let re = MATCH_TERM_CACHE.get(trimmed);
	if (!re) {
		const escaped = trimmed.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
		const startBoundary = /^[\p{L}\p{N}\p{M}]/u.test(trimmed) ? "(?<![\\p{L}\\p{N}\\p{M}])" : "";
		const endBoundary = /[\p{L}\p{N}\p{M}]$/u.test(trimmed) ? "(?![\\p{L}\\p{N}\\p{M}])" : "";
		re = new RegExp(`${startBoundary}${escaped}${endBoundary}`, "iu");
		MATCH_TERM_CACHE.set(trimmed, re);
	}
	return re.test(text);
}
