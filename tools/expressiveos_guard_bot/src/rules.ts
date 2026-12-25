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

// Excludes emoji joiner (\u200D) and variation selectors (\uFE00-\uFE0F) unless \u200D touches ASCII letters/digits.
const NON_EMOJI_OBFUSCATOR_RE =
	/[\u200B\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF\u00AD\u034F\u061C\u180E]/;
const LATIN_ZWNJ_RE = /[a-zA-Z0-9]\u200C|\u200C[a-zA-Z0-9]/;
const LATIN_ZWJ_RE = /[a-zA-Z0-9]\u200D|\u200D[a-zA-Z0-9]/;

const CLICKFIX_TRIGGER_RE = /(?<![\p{L}\p{N}])(?:win|windows)\s*\+\s*r(?![\p{L}\p{N}])/iu;
const CLICKFIX_EXEC_RE =
	/(?<![\p{L}\p{N}])(?:ctrl\s*\+\s*v|powershell|mshta|cmd\.exe|iex|irm)(?![\p{L}\p{N}])/iu;

const EXTRA_EN_MIGRATION_RE =
	/(?<![\p{L}\p{N}])(?:is|are|has|have|was)\s+(?:moving|moved|migrating|migrated|transitioning|transitioned|relocating|relocated|closing)(?![\p{L}\p{N}])/iu;
const EXTRA_VERIFICATION_RE =
	/(?<![\p{L}\p{N}])(?:verify\s+(?:you\s+are|you're|that\s+you\s+are|i'm|i\s+am)\s+(?:a\s+)?human|safeguard(?:\s*[:\-]\s*verify|\s+bot|\s+verification))(?![\p{L}\p{N}])/iu;
const EXTRA_CODE_PHISH_RE =
	/(?<![\p{L}\p{N}])(?:5[-\s]?digit\s+(?:telegram\s+)?(?:login\s+)?code|session\s+string|2fa\s+password|cloud\s+password)(?![\p{L}\p{N}])/iu;
const EXTRA_INVESTMENT_RE =
	/(?<![\p{L}\p{N}])(?:daily\s+return|double\s+your|crypto\s+signals?|airdrop\s+claim)(?![\p{L}\p{N}])/iu;

const ROI_RE =
	/[\$\u20AC\u00A3\u00A5\u20B9]\s*\d[\d,.]*\s*(?:->|\u2192|=>|to)\s*[\$\u20AC\u00A3\u00A5\u20B9]\s*\d|(?<![\p{L}\p{N}])(?:[2-9]\d?x|100%)(?![\p{L}\p{N}])/iu;

const PAYMENT_LURE_RE =
	/(?<![\p{L}\p{N}])(?:paypal|venmo|cashapp|cash\s+app|zelle|crypto|bitcoin|btc|eth|usdt|wire\s+transfer|gift\s+card|send\s+(?:money|funds|payment)|pay\s+me)(?![\p{L}\p{N}])/iu;

const NEGATION_PREFIX_RE =
	/(?<![\p{L}\p{N}])(?:don't|do\s+not|dont|never|not\s+to|shouldn't|should\s+not|mustn't|must\s+not|avoid|stop)(?:\s+ever)?\s+$/iu;

const MIN_GROUP_REF_LEN = 5;
const MIN_ADMIN_MATCH_LEN = 4;

function hasRealObfuscation(views: TextViews): boolean {
	return (
		NON_EMOJI_OBFUSCATOR_RE.test(views.raw) ||
		LATIN_ZWNJ_RE.test(views.raw) ||
		LATIN_ZWJ_RE.test(views.raw) ||
		views.hasMixedScriptToken
	);
}

function matchesTermInViews(views: TextViews, term: string): boolean {
	const tv = normalizeText(term);
	if (!tv.native) return false;
	const cjk = CJK_RE.test(tv.native);
	return (
		matchTerm(views.native, tv.native, cjk) ||
		(views.nativeZwnjSpaced !== views.native && matchTerm(views.nativeZwnjSpaced, tv.nativeZwnjSpaced, cjk)) ||
		(views.latinFolded !== views.native && matchTerm(views.latinFolded, tv.latinFolded, cjk)) ||
		matchTerm(views.folded, tv.folded, cjk)
	);
}

function hasExactGroupRef(views: TextViews, groupTitle: string, groupUsername?: string): boolean {
	const titleViews = normalizeText(groupTitle);
	if (titleViews.folded.length >= MIN_GROUP_REF_LEN && matchesTermInViews(views, groupTitle)) {
		return true;
	}
	const cleanUser = groupUsername?.trim().replace(/^@+/, "");
	if (cleanUser) {
		const userViews = normalizeText(cleanUser);
		if (userViews.folded.length >= MIN_GROUP_REF_LEN && matchesTermInViews(views, `@${cleanUser}`)) {
			return true;
		}
	}
	return false;
}

function hasUnnegatedRequestVerb(views: TextViews): boolean {
	const matches = matchSlot(views, "requestVerb");
	if (matches.length === 0) return false;

	for (const m of matches) {
		const tv = normalizeText(m.term);
		const isCjk = CJK_RE.test(tv.native);
		const pairs: ReadonlyArray<[string, string]> =
			tv.native !== tv.folded || views.native !== views.folded
				? [
						[views.native, tv.native],
						[views.folded, tv.folded],
					]
				: [[views.native, tv.native]];

		let sawOccurrence = false;
		for (const [text, term] of pairs) {
			if (!term) continue;
			const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
			const startBoundary = !isCjk && /^[\p{L}\p{N}\p{M}]/u.test(term) ? "(?<![\\p{L}\\p{N}\\p{M}])" : "";
			const endBoundary = !isCjk && /[\p{L}\p{N}\p{M}]$/u.test(term) ? "(?![\\p{L}\\p{N}\\p{M}])" : "";
			const re = new RegExp(`${startBoundary}${escaped}${endBoundary}`, "giu");
			for (const hit of text.matchAll(re)) {
				sawOccurrence = true;
				const idx = hit.index ?? 0;
				const prefix = text.slice(Math.max(0, idx - 32), idx);
				if (!NEGATION_PREFIX_RE.test(prefix)) {
					return true;
				}
			}
		}
		if (!sawOccurrence) {
			return true;
		}
	}
	return false;
}

function matchesAdminIdentity(msg: GuardMessage, norm: NormalizedMessage, admins: readonly AdminRecord[]): boolean {
	const senderUserFolded = msg.from?.username
		? normalizeText(msg.from.username.replace(/^@+/, "")).folded
		: "";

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
				norm.senderNameFolded === adminUser.folded)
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
		matchSlot(views, "migrationVerb").length > 0 || EXTRA_EN_MIGRATION_RE.test(views.folded);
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
	const hasCodePhishNoun =
		matchSlot(views, "codePhishNoun").length > 0 || EXTRA_CODE_PHISH_RE.test(views.folded);
	const hasCodeDirectRequest = hasCodePhishNoun && hasUnnegatedRequestVerb(views) && !metaOrWarning;
	if (
		(hasAccountThreat && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp || hasContactLure)) ||
		(hasCodePhishNoun && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp)) ||
		hasCodeDirectRequest
	) {
		addRule("R3", 100);
	}

	// R4: Crypto drainer / investment scam template (requires 2+ strong components).
	const hasSeedPhrase = matchSlot(views, "seedPhrase").length > 0;
	const hasInvestmentLure =
		matchSlot(views, "investmentLure").length > 0 || EXTRA_INVESTMENT_RE.test(views.folded);
	const hasRoi = ROI_RE.test(views.folded);
	if (
		(hasSeedPhrase && (norm.hasNonAllowlistedUrl || hasButtonOrWebApp || hasContactLure)) ||
		(hasInvestmentLure &&
			(hasContactLure || hasNonAllowlistedWhatsApp || hasNonAllowlistedInvite || norm.hasNonAllowlistedUrl || hasRoi))
	) {
		addRule("R4", 100);
	}

	// R5: Admin-name/username impersonation (+100 with lure, +60 alert without lure).
	if (matchesAdminIdentity(msg, norm, ctx.admins)) {
		const hasAdminLure = matchSlot(views, "adminLure").length > 0;
		const hasImpersonationLure =
			hasContactLure ||
			hasAdminLure ||
			hasCodePhishNoun ||
			hasSeedPhrase ||
			hasInvestmentLure ||
			hasAccountThreat ||
			norm.hasNonAllowlistedUrl ||
			hasButtonOrWebApp ||
			PAYMENT_LURE_RE.test(views.folded);
		addRule("R5", hasImpersonationLure ? 100 : 60);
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
