// Pure deterministic multi-language scam and spam scoring engine (zero LLM calls).

import type { AdminRecord, CasMode } from "./env.ts";
import { hasMetaOrWarning, matchSlot } from "./lexicon.ts";
import {
	matchTerm,
	normalizeMessage,
	normalizeText,
	type GuardMessage,
	type NormalizedMessage,
	type TextViews,
} from "./normalize.ts";

export interface EvalContext {
	chatId: number;
	groupTitle: string;
	groupUsername?: string;
	admins: readonly AdminRecord[];
	allowHosts: ReadonlySet<string>;
	allowTgHandles: ReadonlySet<string>;
	allowChannelIds: ReadonlySet<number>;
	allowBotIds: ReadonlySet<number>;
	allowUserIds: ReadonlySet<number>;
	minBanScore: number;
	alertScore: number;
	casMode: CasMode;
	casListed: boolean;
	edited: boolean;
}

export interface Verdict {
	action: "none" | "alert" | "ban";
	score: number;
	rules: string[];
	exemptReason?: string;
	norm: NormalizedMessage;
}

const CJK_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
const LATIN_RE = /\p{Script=Latin}/u;

// Excludes emoji joiner (\u200D), variation selectors (\uFE00-\uFE0F), and routine LTR/RTL marks (\u200E/\u200F).
const NON_EMOJI_OBFUSCATOR_RE =
	/[\u200B\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF\u00AD\u034F\u061C\u180E]/;
const LATIN_ZWNJ_RE = /[a-zA-Z0-9]\u200C|\u200C[a-zA-Z0-9]/;
const LATIN_ZWJ_RE = /[a-zA-Z0-9]\u200D|\u200D[a-zA-Z0-9]/;

const CLICKFIX_TRIGGER_RE = /(?<![\p{L}\p{N}])(?:win|windows)\s*\+\s*r(?![\p{L}\p{N}])/iu;
const CLICKFIX_EXEC_RE =
	/(?<![\p{L}\p{N}])(?:ctrl\s*\+\s*v|powershell|mshta|cmd\.exe|iex|irm)(?![\p{L}\p{N}])/iu;

const REAL_IS_CLOSING_RE =
	/(?<![\p{L}\p{N}])(?:is|are|was)\s+closing(?!\s+in(?![\p{L}\p{N}]))(?:\s+(?:down|soon|permanently|today|tonight|tomorrow)|(?=\s*[.,!]|$))/iu;
const EXTRA_EN_MIGRATION_RE =
	/(?<![\p{L}\p{N}])(?:(?:is|are|has|have|was)\s+(?:moving|moved|migrating|migrated|transitioning|transitioned|relocating|relocated)\s+(?:to|into|over\s+to))(?![\p{L}\p{N}])/iu;
const EXTRA_EN_BARE_MIGRATION_RE =
	/(?<![\p{L}\p{N}])(?:is|are|has|have|was)\s+(?:moving|moved|migrating|migrated|transitioning|transitioned|relocating|relocated)(?![\p{L}\p{N}])/iu;
const EXTRA_VERIFICATION_RE =
	/(?<![\p{L}\p{N}])(?:verify\s+(?:you\s+are|you're|that\s+you\s+are|i'm|i\s+am)\s+(?:a\s+)?human|safeguard(?:\s*[:\-]\s*verify|\s+bot|\s+verification))(?![\p{L}\p{N}])/iu;
const EXTRA_CODE_PHISH_RE =
	/(?<![\p{L}\p{N}])(?:5[-\s]?digit\s+(?:telegram\s+)?(?:login\s+)?code|session\s+string|2fa\s+password|cloud\s+password)(?![\p{L}\p{N}])/iu;
const EXTRA_REQUEST_VERB_RE =
	/(?<![\p{L}\p{N}])(?:type\s+your|reply\s+with(?:\s+(?:the|your))?)(?![\p{L}\p{N}])/iu;
const EXTRA_INVESTMENT_RE =
	/(?<![\p{L}\p{N}])(?:daily\s+return|double\s+your|crypto\s+signals?|airdrop\s+claim)(?![\p{L}\p{N}])/iu;
const EXTRA_CODE_META_RE =
	/^(?:why\s+(?:does|did|is|are|do|would)|how\s+(?:do|does|can|to)\s+(?:i|we|you)|what\s+is\s+)/iu;

const ROI_RE =
	/[\$\u20AC\u00A3\u00A5\u20B9]\s*\d[\d,.]*\s*(?:->|\u2192|=>|to)\s*[\$\u20AC\u00A3\u00A5\u20B9]\s*\d|(?<![\p{L}\p{N}])(?:[2-9]\d?x\s+(?:profit|returns?|daily|roi|gains?)|100%\s+(?:guaranteed|profit|returns?|roi|gains?)|(?:guaranteed|daily|profit|returns?|roi)\s+100%|(?:profit|returns?|roi|gains?)\s+(?:of\s+)?[2-9]\d{0,2}%|\d{3,}%\s+(?:profit|returns?|roi|gains?))(?![\p{L}\p{N}])/iu;

const R5_PAYMENT_LURE_RE =
	/(?<![\p{L}\p{N}])(?:paypal|venmo|cashapp|cash\s+app|zelle|bitcoin|btc|eth|wire\s+transfer|gift\s+card|send\s+(?:money|funds|payment)|pay\s+me)(?![\p{L}\p{N}])/iu;

const NEUTRAL_R5_CODE_TERMS = new Set(["2fa", "otp"]);

const SPACE_NEGATION_PREFIX_RE =
	/(?<![\p{L}\p{N}])(?:(?:don't|do\s+not|dont|never|not\s+to|shouldn't|should\s+not|mustn't|must\s+not|avoid|stop)(?:\s+ever)?|não|nao|nunca|ne|niemals|nie|nicht|non|никогда\s+не|не|asla|jangan|لا|هرگز|đừng|dung|không|khong|मत|न|no(?=\s+(?:compart|env[ií]|ingres|mand|reenv|introduz|proporcion|entreg|dig)))\s+(?:(?:[\p{L}'-]+\s+){1,3}(?:or|nor|ou|o|oder|или)\s+)?$/iu;
const DIRECT_NEGATION_PREFIX_RE = /(?:n'|不要|请勿|請勿|别|別|切勿|勿)$/iu;
const NEGATION_POSTFIX_RE =
	/^\s*(?:niemals|nie|nicht|jamais|nunca|never|paylaşmayın|paylasmayin|न\s*करें|मत\s*करो|मत\s*करना)(?![\p{L}\p{N}])/iu;
const CLAUSE_PUNCT_RE = /[.!?;:,。！？；：،؛؟]/;

const MIN_GROUP_REF_LEN = 5;
const MIN_ADMIN_MATCH_LEN = 4;
const MAX_CODE_CLAUSE_GAP = 60;

function hasRealObfuscation(views: TextViews): boolean {
	return (
		NON_EMOJI_OBFUSCATOR_RE.test(views.raw) ||
		LATIN_ZWNJ_RE.test(views.raw) ||
		LATIN_ZWJ_RE.test(views.raw) ||
		views.hasMixedScriptToken
	);
}

interface Span {
	start: number;
	end: number;
}

function buildTermRegex(term: string, isCjk: boolean, latinBoundary = false): RegExp {
	const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
	if (isCjk) {
		return new RegExp(escaped, "giu");
	}
	if (latinBoundary) {
		const startBoundary = /^[\p{L}\p{N}\p{M}]/u.test(term) ? "(?<![\\p{Script=Latin}\\p{N}\\p{M}])" : "";
		const endBoundary = /[\p{L}\p{N}\p{M}]$/u.test(term) ? "(?![\\p{Script=Latin}\\p{N}\\p{M}])" : "";
		return new RegExp(`${startBoundary}${escaped}${endBoundary}`, "giu");
	}
	const startBoundary = /^[\p{L}\p{N}\p{M}]/u.test(term) ? "(?<![\\p{L}\\p{N}\\p{M}])" : "";
	const endBoundary = /[\p{L}\p{N}\p{M}]$/u.test(term) ? "(?![\\p{L}\\p{N}\\p{M}])" : "";
	return new RegExp(`${startBoundary}${escaped}${endBoundary}`, "giu");
}

function matchesTermInViews(views: TextViews, term: string, allowScriptTransition = false): boolean {
	const tv = normalizeText(term);
	if (!tv.native) return false;
	const cjk = CJK_RE.test(tv.native);
	const latinBoundary = allowScriptTransition && !cjk && LATIN_RE.test(tv.native);
	if (latinBoundary) {
		return (
			buildTermRegex(tv.native, false, true).test(views.native) ||
			(views.nativeZwnjSpaced !== views.native &&
				buildTermRegex(tv.nativeZwnjSpaced, false, true).test(views.nativeZwnjSpaced)) ||
			(views.latinFolded !== views.native && buildTermRegex(tv.latinFolded, false, true).test(views.latinFolded)) ||
			buildTermRegex(tv.folded, false, true).test(views.folded)
		);
	}
	return (
		matchTerm(views.native, tv.native, cjk) ||
		(views.nativeZwnjSpaced !== views.native && matchTerm(views.nativeZwnjSpaced, tv.nativeZwnjSpaced, cjk)) ||
		(views.latinFolded !== views.native && matchTerm(views.latinFolded, tv.latinFolded, cjk)) ||
		matchTerm(views.folded, tv.folded, cjk)
	);
}

function hasExactGroupRef(views: TextViews, groupTitle: string, groupUsername?: string): boolean {
	const titleViews = normalizeText(groupTitle);
	if (titleViews.folded.length >= MIN_GROUP_REF_LEN && matchesTermInViews(views, groupTitle, true)) {
		return true;
	}
	const cleanUser = groupUsername?.trim().replace(/^@+/, "");
	if (cleanUser) {
		const userViews = normalizeText(cleanUser);
		if (userViews.folded.length >= MIN_GROUP_REF_LEN && matchesTermInViews(views, `@${cleanUser}`, true)) {
			return true;
		}
	}
	return false;
}

function isNegatedHit(text: string, start: number, end: number): boolean {
	const prefix = text.slice(Math.max(0, start - 48), start);
	if (SPACE_NEGATION_PREFIX_RE.test(prefix) || DIRECT_NEGATION_PREFIX_RE.test(prefix)) {
		return true;
	}
	const postfix = text.slice(end, end + 24);
	return NEGATION_POSTFIX_RE.test(postfix);
}

function hasNearbyUnnegatedCodeRequest(views: TextViews): boolean {
	const requestMatches = matchSlot(views, "requestVerb");
	const nounMatches = matchSlot(views, "codePhishNoun");
	if (requestMatches.length === 0 && !EXTRA_REQUEST_VERB_RE.test(views.folded)) return false;
	if (nounMatches.length === 0 && !EXTRA_CODE_PHISH_RE.test(views.folded)) return false;

	// Evaluate "folded" first so EXTRA_* regexes are never skipped when views.native === views.folded.
	const viewKeys: ReadonlyArray<"folded" | "native" | "nativeZwnjSpaced" | "latinFolded"> = [
		"folded",
		"native",
		"nativeZwnjSpaced",
		"latinFolded",
	];
	const seenTexts = new Set<string>();

	for (const key of viewKeys) {
		const text = views[key];
		if (!text || seenTexts.has(text)) continue;
		seenTexts.add(text);

		const verbSpans: Span[] = [];
		for (const m of requestMatches) {
			const tv = normalizeText(m.term);
			if (key === "folded" && !LATIN_RE.test(tv.native)) continue;
			const term = tv[key];
			if (!term) continue;
			const re = buildTermRegex(term, CJK_RE.test(tv.native));
			for (const hit of text.matchAll(re)) {
				const start = hit.index ?? 0;
				const end = start + hit[0].length;
				if (!isNegatedHit(text, start, end)) {
					verbSpans.push({ start, end });
				}
			}
		}
		if (key === "folded") {
			for (const hit of text.matchAll(new RegExp(EXTRA_REQUEST_VERB_RE.source, "giu"))) {
				const start = hit.index ?? 0;
				const end = start + hit[0].length;
				if (!isNegatedHit(text, start, end)) {
					verbSpans.push({ start, end });
				}
			}
		}
		if (verbSpans.length === 0) continue;

		const nounSpans: Span[] = [];
		for (const m of nounMatches) {
			const tv = normalizeText(m.term);
			if (key === "folded" && !LATIN_RE.test(tv.native)) continue;
			const term = tv[key];
			if (!term) continue;
			const re = buildTermRegex(term, CJK_RE.test(tv.native));
			for (const hit of text.matchAll(re)) {
				const start = hit.index ?? 0;
				nounSpans.push({ start, end: start + hit[0].length });
			}
		}
		if (key === "folded") {
			for (const hit of text.matchAll(new RegExp(EXTRA_CODE_PHISH_RE.source, "giu"))) {
				const start = hit.index ?? 0;
				nounSpans.push({ start, end: start + hit[0].length });
			}
		}

		for (const v of verbSpans) {
			for (const n of nounSpans) {
				const gapStart = v.end <= n.start ? v.end : n.end <= v.start ? n.end : -1;
				const gapEnd = v.end <= n.start ? n.start : n.end <= v.start ? v.start : -1;
				if (gapStart === -1) {
					return true;
				}
				if (gapEnd - gapStart <= MAX_CODE_CLAUSE_GAP && !CLAUSE_PUNCT_RE.test(text.slice(gapStart, gapEnd))) {
					return true;
				}
			}
		}
	}
	return false;
}

function matchesAdminIdentity(msg: GuardMessage, norm: NormalizedMessage, admins: readonly AdminRecord[]): boolean {
	const senderUserFolded = msg.from?.username
		? normalizeText(msg.from.username.replace(/^@+/, "")).folded
		: "";
	const senderNameNoAt = norm.senderNameFolded.replace(/^@+/, "");

	for (const admin of admins) {
		const adminName = normalizeText(admin.name);
		if (
			adminName.folded.length >= MIN_ADMIN_MATCH_LEN &&
			(norm.senderNameNative === adminName.native || norm.senderNameFolded === adminName.folded)
		) {
			return true;
		}

		const adminUser = admin.username ? normalizeText(admin.username.replace(/^@+/, "")) : null;
		if (
			adminUser &&
			adminUser.folded.length >= MIN_ADMIN_MATCH_LEN &&
			((senderUserFolded && senderUserFolded === adminUser.folded) ||
				norm.senderNameFolded === adminUser.folded ||
				senderNameNoAt === adminUser.folded)
		) {
			return true;
		}
	}
	return false;
}

function checkExemption(msg: GuardMessage, ctx: EvalContext, adminIds: ReadonlySet<number>): string | undefined {
	if (msg.sender_chat?.id === ctx.chatId) return "group_anon";
	if (msg.sender_chat && ctx.allowChannelIds.has(msg.sender_chat.id)) return "allow_channel";
	if (msg.from && adminIds.has(msg.from.id)) return "admin";
	if (msg.from && ctx.allowBotIds.has(msg.from.id)) return "allow_bot";
	if (msg.from && ctx.allowUserIds.has(msg.from.id)) return "allow_user";
	return undefined;
}

export function evaluateMessage(msg: GuardMessage, ctx: EvalContext): Verdict {
	const adminIds = new Set<number>();
	const exemptBotIds = new Set<number>(ctx.allowBotIds);
	for (const admin of ctx.admins) {
		adminIds.add(admin.id);
		exemptBotIds.add(admin.id);
	}

	const norm = normalizeMessage(msg, ctx.allowHosts, ctx.allowTgHandles, ctx.allowChannelIds, exemptBotIds);
	const exemptReason = checkExemption(msg, ctx, adminIds);
	if (exemptReason) {
		return { action: "none", score: 0, rules: [], exemptReason, norm };
	}

	let score = 0;
	const rules: string[] = [];
	const seenRules = new Set<string>();
	const addRule = (id: string, points: number): void => {
		if (seenRules.has(id) || points <= 0) return;
		seenRules.add(id);
		rules.push(id);
		score += points;
	};

	const { views } = norm;
	const hasNonAllowlistedMiniApp = norm.urls.some((u) => !u.isAllowed && u.isTelegramMiniApp);
	const hasNonAllowlistedInvite = norm.urls.some((u) => !u.isAllowed && u.isTelegramInvite);
	const hasNonAllowlistedShortener = norm.urls.some((u) => !u.isAllowed && u.isShortener);
	const hasNonAllowlistedWhatsApp = norm.urls.some((u) => !u.isAllowed && u.isWhatsApp);
	const hasButtonOrWebApp = norm.hasNonAllowlistedButton || norm.hasWebApp;
	const hasExternalPayload =
		norm.hasNonAllowlistedUrl || norm.hasButtonPayload || norm.hasWebApp || norm.hasNonAllowlistedViaBot;

	const metaOrWarning = hasMetaOrWarning(views);

	const exactGroupRef = hasExactGroupRef(views, ctx.groupTitle, ctx.groupUsername);
	const cleanUsername = ctx.groupUsername?.trim().replace(/^@+/, "");
	const usernameRef = Boolean(
		cleanUsername &&
			normalizeText(cleanUsername).folded.length >= MIN_GROUP_REF_LEN &&
			matchesTermInViews(views, cleanUsername),
	);
	const hasGroupRef = exactGroupRef || usernameRef || matchSlot(views, "groupPronouns").length > 0;
	const hasMigrationVerb =
		matchSlot(views, "migrationVerb").some((m) =>
			m.term.trim().toLowerCase() === "is closing" ? REAL_IS_CLOSING_RE.test(views.folded) : true,
		) ||
		EXTRA_EN_MIGRATION_RE.test(views.folded) ||
		REAL_IS_CLOSING_RE.test(views.folded) ||
		((hasButtonOrWebApp || hasNonAllowlistedMiniApp) && EXTRA_EN_BARE_MIGRATION_RE.test(views.folded));
	const hasMigrationTargetOrCta =
		matchSlot(views, "newGroupNoun").length > 0 ||
		matchSlot(views, "launchCta").length > 0 ||
		hasButtonOrWebApp ||
		hasNonAllowlistedMiniApp;

	// R1 / R1b: Fake group migration / "Launch" phishing (and language-independent exact-title + payload).
	const r1bPayload = hasButtonOrWebApp || hasNonAllowlistedMiniApp || norm.hasNonAllowlistedViaBot;
	if (hasGroupRef && hasMigrationVerb && hasMigrationTargetOrCta) {
		addRule("R1", !hasExternalPayload && metaOrWarning ? 60 : 100);
	} else if (exactGroupRef && r1bPayload) {
		addRule("R1b", 100);
	}

	// R2: ClickFix OS run-dialog lure or fake Safeguard / verification paired with external payload.
	const hasClickFix = CLICKFIX_TRIGGER_RE.test(views.folded) && CLICKFIX_EXEC_RE.test(views.folded);
	const hasVerificationLure =
		matchSlot(views, "verificationLure").length > 0 || EXTRA_VERIFICATION_RE.test(views.folded);
	if (hasClickFix || (hasVerificationLure && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp))) {
		addRule("R2", 100);
	}

	// R3: Telegram account-takeover / login-code phishing.
	const hasContactLure = matchSlot(views, "contactLure").length > 0;
	const hasAccountThreat = matchSlot(views, "accountThreat").length > 0;
	const codePhishMatches = matchSlot(views, "codePhishNoun");
	const hasCodePhishNoun = codePhishMatches.length > 0 || EXTRA_CODE_PHISH_RE.test(views.folded);
	const isCodeMeta = metaOrWarning || EXTRA_CODE_META_RE.test(views.folded);
	const hasCodeUrlPhish =
		hasCodePhishNoun && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp) && (!isCodeMeta || r1bPayload);
	const hasCodeDirectRequest = hasCodePhishNoun && !metaOrWarning && hasNearbyUnnegatedCodeRequest(views);
	if (
		(hasAccountThreat && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp || hasContactLure)) ||
		hasCodeUrlPhish ||
		hasCodeDirectRequest
	) {
		addRule("R3", 100);
	}

	// R4: Crypto drainer / investment scam template (requires 2+ strong components; bare "usdt" excluded).
	const hasSeedPhrase = matchSlot(views, "seedPhrase").length > 0;
	const hasInvestmentLure =
		matchSlot(views, "investmentLure").some((m) => m.term.trim().toLowerCase() !== "usdt") ||
		EXTRA_INVESTMENT_RE.test(views.folded);
	const hasRoi = ROI_RE.test(views.folded);
	if (
		(hasSeedPhrase && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp || hasContactLure)) ||
		(hasInvestmentLure &&
			(hasContactLure || hasNonAllowlistedWhatsApp || hasNonAllowlistedInvite || norm.hasNonAllowlistedUrl || hasRoi))
	) {
		addRule("R4", 100);
	}

	// R5: Admin-name/username impersonation (+100 with non-neutral lure, +60 alert without lure or on meta question).
	if (matchesAdminIdentity(msg, norm, ctx.admins)) {
		const hasAdminLure = matchSlot(views, "adminLure").length > 0;
		const hasNonNeutralCodeLure =
			codePhishMatches.some((m) => !NEUTRAL_R5_CODE_TERMS.has(m.term.trim().toLowerCase())) ||
			EXTRA_CODE_PHISH_RE.test(views.folded);
		const hasImpersonationLure =
			hasContactLure ||
			hasAdminLure ||
			hasNonNeutralCodeLure ||
			hasSeedPhrase ||
			hasInvestmentLure ||
			hasAccountThreat ||
			norm.hasNonAllowlistedUrl ||
			hasButtonOrWebApp ||
			R5_PAYMENT_LURE_RE.test(views.folded);
		const capForMeta = metaOrWarning && !hasExternalPayload;
		addRule("R5", hasImpersonationLure && !capForMeta ? 100 : 60);
	}

	// R6: Structural payload boosters (never solo-ban).
	if (hasButtonOrWebApp || hasNonAllowlistedMiniApp) addRule("R6:button", 50);
	if (norm.hasNonAllowlistedViaBot) addRule("R6:via_bot", 40);
	if (hasNonAllowlistedInvite) addRule("R6:invite", 40);
	if (hasNonAllowlistedShortener) addRule("R6:shortener", 40);
	if (norm.hasNonAllowlistedExternalReply) addRule("R6:external_reply", 35);
	if (score >= 40 && hasRealObfuscation(views)) addRule("R6:obfuscation", 20);

	// R7: Combot Anti-Spam (CAS) mode handling.
	if (ctx.casListed) {
		if (ctx.casMode === "ban") addRule("R7:cas", 100);
		else if (ctx.casMode === "alert") addRule("R7:cas", 50);
	}

	const action: Verdict["action"] =
		score >= ctx.minBanScore ? "ban" : score >= ctx.alertScore ? "alert" : "none";

	return { action, score, rules, norm };
}
