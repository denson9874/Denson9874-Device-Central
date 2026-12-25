import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
	extractUrls,
	isAllowedHost,
	matchTerm,
	normalizeMessage,
	normalizeText,
	type GuardMessage,
} from "../src/normalize.ts";
import { DEFAULT_ALLOW_HOSTS, NEWS_CHANNEL, ROSE_ID } from "./world.ts";

const ALLOW_HOSTS = new Set(DEFAULT_ALLOW_HOSTS.split(",").map((s) => s.trim().toLowerCase()));
const ALLOW_HANDLES = new Set(["expressivegroup", "expressivelauncherfeedback"]);
const ALLOW_CHANNELS = new Set([NEWS_CHANNEL]);
const ADMIN_BOTS = new Set([ROSE_ID]);

function makeMsg(overrides: Partial<GuardMessage> = {}): GuardMessage {
	return {
		message_id: 101,
		date: 1798218000,
		chat: { id: -1004427242312, type: "supergroup", title: "Expressive Group Chat" },
		from: { id: 42, first_name: "RandomUser", username: "randomuser" },
		...overrides,
	};
}

describe("normalizeText", () => {
	it("strips all specified zero-width and invisible formatting characters and sets zeroWidthStripped", () => {
		const invisibles = [
			"\u200B",
			"\u200D",
			"\u200E",
			"\u200F",
			"\u202E",
			"\u2060",
			"\uFEFF",
			"\u00AD",
			"\u034F",
			"\u061C",
			"\u180E",
			"\uFE0F",
		];
		for (const ch of invisibles) {
			const views = normalizeText(`trans${ch}ition`);
			assert.equal(views.native, "transition", `expected native to strip U+${ch.charCodeAt(0).toString(16).toUpperCase()}`);
			assert.equal(views.folded, "transition");
			assert.equal(views.zeroWidthStripped, true, `expected zeroWidthStripped for U+${ch.charCodeAt(0).toString(16).toUpperCase()}`);
		}

		const clean = normalizeText("Regular message");
		assert.equal(clean.zeroWidthStripped, false);
	});

	it("folds mathematical bold via NFKC in both native and folded", () => {
		const views = normalizeText("𝐓𝐡𝐞 𝐜𝐡𝐚𝐭");
		assert.equal(views.native, "the chat");
		assert.equal(views.folded, "the chat");
		assert.equal(views.hasMixedScriptToken, false);
	});

	it("detects Cyrillic homoglyph spoofing in mixed-script tokens while preserving native", () => {
		// Cyrillic 'о' (U+043E) in "Grоup"
		const spoofed = normalizeText("Expressive Gr\u043Eup Chat");
		assert.equal(spoofed.native, "expressive gr\u043Eup chat");
		assert.equal(spoofed.folded, "expressive group chat");
		assert.equal(spoofed.hasMixedScriptToken, true);

		// Greek 'α' (U+03B1) in "αpp"
		const greekMixed = normalizeText("Launch \u03B1pp");
		assert.equal(greekMixed.folded, "launch app");
		assert.equal(greekMixed.hasMixedScriptToken, true);
	});

	it("preserves pure Russian Cyrillic in native without flagging mixed-script", () => {
		const ru = normalizeText("Этот чат переходит в новую группу");
		assert.equal(ru.native, "этот чат переходит в новую группу");
		assert.equal(ru.hasMixedScriptToken, false);
	});

	it("handles Persian ZWNJ dual views, Arabic tatweel/harakat, and Devanagari matras (Review Focus #1)", () => {
		const fa = normalizeText("این گروه منتقل می\u200Cشود");
		assert.equal(fa.native, "این گروه منتقل میشود");
		assert.equal(fa.nativeZwnjSpaced, "این گروه منتقل می شود");

		const zwnjObfuscated = normalizeText("tr\u200Cansition");
		assert.equal(zwnjObfuscated.native, "transition");

		const ar = normalizeText("مـجـمـوعـة جَدِيدَة\u0670");
		assert.equal(ar.native, "مجموعة جديدة");

		const hi = normalizeText("यह समूह नए ग्रुप में जा रहा है");
		assert.equal(hi.native, "यह समूह नए ग्रुप में जा रहा है");
		assert.equal(hi.latinFolded, "यह समूह नए ग्रुप में जा रहा है");
		assert.ok(hi.latinFolded.includes("\u093E"));
		assert.ok(hi.latinFolded.includes("\u0947"));
		assert.ok(hi.latinFolded.includes("\u094D"));
		assert.ok(hi.latinFolded.includes("\u0902"));

		// Only Latin combining accents are stripped in latinFolded; Cyrillic й/ё stay intact
		const mixed = normalizeText("Café naïve йё");
		assert.equal(mixed.latinFolded, "cafe naive йё");
	});

	it("collapses whitespace and normalizes curly quotes", () => {
		const views = normalizeText("Press  the \n “Launch”\tbutton");
		assert.equal(views.native, 'press the "launch" button');
	});

	it("strips combining diacritics on homoglyph-rewritten characters in folded while preserving untouched Cyrillic/Greek marks", () => {
		const homoglyphAccented = normalizeText("tr\u0430\u0301nsition");
		assert.equal(homoglyphAccented.folded, "transition");

		const untouchedMarks = normalizeText("й \u03C3\u0301");
		assert.equal(untouchedMarks.folded, "й \u03C3\u0301");
	});

	it("maps uppercase Greek confusables in folded before lowercasing without mutating native (final fix #5)", () => {
		const views = normalizeText("tra\u039Dsitioning \u0397\u039C\u0396\u03A4\u039A\u0392\u03A1\u0391\u0395\u0399\u039F\u03A7\u03A5");
		assert.equal(views.native, "tra\u03BD\u0073itioning \u03B7\u03BC\u03B6\u03C4\u03BA\u03B2\u03C1\u03B1\u03B5\u03B9\u03BF\u03C7\u03C5");
		assert.equal(views.folded, "transitioning hmztkbpaeioxy");
		assert.equal(views.hasMixedScriptToken, true);
	});
});

describe("isAllowedHost and extractUrls", () => {
	it("checks exact and subdomain hosts strictly without suffix/prefix bypasses (Review Focus #3)", () => {
		assert.equal(isAllowedHost("github.com", ALLOW_HOSTS), true);
		assert.equal(isAllowedHost("raw.github.com", ALLOW_HOSTS), true);
		assert.equal(isAllowedHost("GITHUB.COM.", ALLOW_HOSTS), true);

		assert.equal(isAllowedHost("github.com.evil.xyz", ALLOW_HOSTS), false);
		assert.equal(isAllowedHost("evil-github.com", ALLOW_HOSTS), false);
		assert.equal(isAllowedHost("evil.xyz", ALLOW_HOSTS), false);
	});

	it("strips URL userinfo so github.com@evil.xyz resolves host to evil.xyz (Review Focus #3)", () => {
		const msg = makeMsg({ text: "Click https://github.com@evil.xyz/phish" });
		const urls = extractUrls(msg, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(urls.length, 1);
		assert.equal(urls[0].host, "evil.xyz");
		assert.equal(urls[0].path, "/phish");
		assert.equal(urls[0].isAllowed, false);
	});

	it("enforces exact Telegram handle boundaries (Review Focus #3)", () => {
		const botMsg = makeMsg({ text: "Join https://t.me/ExpressiveGroupBot" });
		const botUrls = extractUrls(botMsg, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(botUrls.length, 1);
		assert.equal(botUrls[0].tgHandle, "expressivegroupbot");
		assert.equal(botUrls[0].isAllowed, false);
		assert.equal(botUrls[0].isTelegramBot, true);

		const groupMsg = makeMsg({ text: "See https://t.me/ExpressiveGroup/112" });
		const groupUrls = extractUrls(groupMsg, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(groupUrls.length, 1);
		assert.equal(groupUrls[0].tgHandle, "expressivegroup");
		assert.equal(groupUrls[0].isAllowed, true);
		assert.equal(groupUrls[0].isTelegramBot, false);
	});

	it("extracts URLs from text_link entities, caption_entities, inline_keyboard, link_preview_options, and scheme-less links (Review Focus #5)", () => {
		const msgWithTextLink = makeMsg({
			text: "Click here",
			entities: [{ type: "text_link", offset: 0, length: 10, url: "https://t.me/FakeBot/startapp" }],
		});
		const textLinkUrls = extractUrls(msgWithTextLink, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(textLinkUrls.length, 1);
		assert.equal(textLinkUrls[0].isTelegramMiniApp, true);
		assert.equal(textLinkUrls[0].isTelegramBot, true);
		assert.equal(textLinkUrls[0].isAllowed, false);

		const msgWithCaptionLink = makeMsg({
			caption: "Tap here to migrate",
			caption_entities: [{ type: "text_link", offset: 0, length: 8, url: "https://evil.xyz/drain" }],
		});
		const captionUrls = extractUrls(msgWithCaptionLink, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(captionUrls.length, 1);
		assert.equal(captionUrls[0].host, "evil.xyz");
		assert.equal(captionUrls[0].isAllowed, false);

		const msgWithButtonsAndPreview = makeMsg({
			text: "Check buttons",
			reply_markup: {
				inline_keyboard: [
					[
						{ text: "Launch", web_app: { url: "https://miniapp.evil.xyz/app" } },
						{ text: "Login", login_url: { url: "https://login.evil.xyz/auth" } },
						{ text: "Open", url: "https://t.me/+InviteHash123" },
					],
				],
			},
			link_preview_options: { url: "https://preview.evil.xyz/card" },
		});
		const comboUrls = extractUrls(msgWithButtonsAndPreview, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.deepEqual(
			comboUrls.map((u) => u.host),
			["miniapp.evil.xyz", "login.evil.xyz", "t.me", "preview.evil.xyz"],
		);
		assert.equal(comboUrls[2].isTelegramInvite, true);

		const schemeless = makeMsg({
			text: "Try t.me/FakeBot/startapp or bit.ly/abc or wa.me/15551234567",
		});
		const schemelessUrls = extractUrls(schemeless, ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(schemelessUrls.length, 3);
		assert.equal(schemelessUrls[0].isTelegramMiniApp, true);
		assert.equal(schemelessUrls[0].isTelegramBot, true);
		assert.equal(schemelessUrls[1].isShortener, true);
		assert.equal(schemelessUrls[2].isWhatsApp, true);
	});

	it("parses <handle>.t.me subdomains without path-based handle bypass and rejects multi-label subdomains", () => {
		const spoofedSub = extractUrls(makeMsg({ text: "https://evilbot.t.me/expressivegroup" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(spoofedSub.length, 1);
		assert.equal(spoofedSub[0].tgHandle, "evilbot");
		assert.equal(spoofedSub[0].isAllowed, false);
		assert.equal(spoofedSub[0].isTelegramBot, true);
		assert.equal(spoofedSub[0].isTelegramMiniApp, true);

		const startappSub = extractUrls(makeMsg({ text: "https://fakebot.t.me/startapp" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(startappSub.length, 1);
		assert.equal(startappSub[0].tgHandle, "fakebot");
		assert.equal(startappSub[0].isTelegramBot, true);
		assert.equal(startappSub[0].isTelegramMiniApp, true);
		assert.equal(startappSub[0].isAllowed, false);

		const bareSub = extractUrls(makeMsg({ text: "https://evilbot.t.me" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(bareSub.length, 1);
		assert.equal(bareSub[0].tgHandle, "evilbot");
		assert.equal(bareSub[0].isTelegramBot, true);
		assert.equal(bareSub[0].isTelegramMiniApp, false);
		assert.equal(bareSub[0].isAllowed, false);

		const allowedSub = extractUrls(makeMsg({ text: "https://expressivegroup.t.me/112" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(allowedSub.length, 1);
		assert.equal(allowedSub[0].tgHandle, "expressivegroup");
		assert.equal(allowedSub[0].isTelegramBot, false);
		assert.equal(allowedSub[0].isAllowed, true);

		const multiSub = extractUrls(makeMsg({ text: "https://a.b.t.me/expressivegroup" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(multiSub.length, 1);
		assert.equal(multiSub[0].tgHandle, undefined);
		assert.equal(multiSub[0].isAllowed, false);

		const normSpoofBtn = normalizeMessage(
			makeMsg({
				reply_markup: { inline_keyboard: [[{ text: "Open", url: "https://evilbot.t.me/expressivegroup" }]] },
			}),
			ALLOW_HOSTS,
			ALLOW_HANDLES,
			ALLOW_CHANNELS,
			ADMIN_BOTS,
		);
		assert.equal(normSpoofBtn.hasNonAllowlistedUrl, true);
		assert.equal(normSpoofBtn.hasNonAllowlistedTelegramHandle, true);
		assert.equal(normSpoofBtn.hasNonAllowlistedButton, true);
	});

	it("extracts URLs obfuscated with zero-width characters or NFKC math bold in text/caption", () => {
		const zwDot = extractUrls(makeMsg({ text: "Join t\u200B.me/FakeBot/startapp" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(zwDot.length, 1);
		assert.equal(zwDot[0].host, "t.me");
		assert.equal(zwDot[0].tgHandle, "fakebot");
		assert.equal(zwDot[0].isTelegramBot, true);
		assert.equal(zwDot[0].isTelegramMiniApp, true);
		assert.equal(zwDot[0].isAllowed, false);

		const zwTrail = extractUrls(makeMsg({ caption: "Open t.me/FakeBot\u200B" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(zwTrail.length, 1);
		assert.equal(zwTrail[0].path, "/FakeBot");
		assert.equal(zwTrail[0].tgHandle, "fakebot");
		assert.equal(zwTrail[0].isTelegramBot, true);

		const nfkcUrl = extractUrls(makeMsg({ text: "Visit \uD835\uDC21\uD835\uDC2D\uD835\uDC2D\uD835\uDC29\uD835\uDC2C://t.me/FakeBot/startapp" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(nfkcUrl.length, 1);
		assert.equal(nfkcUrl[0].tgHandle, "fakebot");
		assert.equal(nfkcUrl[0].isTelegramMiniApp, true);
	});

	it("marks allowlisted t.me handles disallowed with start/startapp and strips www. on TG_HOSTS (final fix #8)", () => {
		const startappHttp = extractUrls(
			makeMsg({ text: "https://t.me/ExpressiveLauncherFeedback?startapp=evil" }),
			ALLOW_HOSTS,
			ALLOW_HANDLES,
		);
		assert.equal(startappHttp.length, 1);
		assert.equal(startappHttp[0].tgHandle, "expressivelauncherfeedback");
		assert.equal(startappHttp[0].isTelegramMiniApp, true);
		assert.equal(startappHttp[0].isAllowed, false);

		const startHttp = extractUrls(
			makeMsg({ text: "https://t.me/ExpressiveLauncherFeedback?start=evil" }),
			ALLOW_HOSTS,
			ALLOW_HANDLES,
		);
		assert.equal(startHttp.length, 1);
		assert.equal(startHttp[0].isTelegramBot, true);
		assert.equal(startHttp[0].isAllowed, false);

		const startappTg = extractUrls(
			makeMsg({ text: "Open", entities: [{ type: "text_link", offset: 0, length: 4, url: "tg://resolve?domain=expressivegroup&startapp=evil" }] }),
			ALLOW_HOSTS,
			ALLOW_HANDLES,
		);
		assert.equal(startappTg.length, 1);
		assert.equal(startappTg[0].tgHandle, "expressivegroup");
		assert.equal(startappTg[0].isTelegramMiniApp, true);
		assert.equal(startappTg[0].isAllowed, false);

		const wwwInvite = extractUrls(makeMsg({ text: "www.t.me/+InviteCode123" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(wwwInvite.length, 1);
		assert.equal(wwwInvite[0].isTelegramInvite, true);
		assert.equal(wwwInvite[0].tgHandle, undefined);
		assert.equal(wwwInvite[0].isAllowed, false);

		const wwwMiniApp = extractUrls(makeMsg({ text: "www.t.me/FakeBot/startapp" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(wwwMiniApp.length, 1);
		assert.equal(wwwMiniApp[0].tgHandle, "fakebot");
		assert.equal(wwwMiniApp[0].isTelegramMiniApp, true);
		assert.equal(wwwMiniApp[0].isTelegramBot, true);
		assert.equal(wwwMiniApp[0].isAllowed, false);

		const wwwAllowed = extractUrls(makeMsg({ text: "www.t.me/ExpressiveGroup" }), ALLOW_HOSTS, ALLOW_HANDLES);
		assert.equal(wwwAllowed.length, 1);
		assert.equal(wwwAllowed[0].tgHandle, "expressivegroup");
		assert.equal(wwwAllowed[0].isAllowed, true);
	});
});

describe("normalizeMessage", () => {
	it("completely ignores reply_to_message and local quote", () => {
		const scamReplyTarget: GuardMessage = {
			message_id: 99,
			date: 1798217900,
			chat: { id: -1004427242312, type: "supergroup" },
			text: 'The chat "Expressive Group Chat" is transitioning to a new group. Press Launch.',
			entities: [{ type: "text_link", offset: 0, length: 4, url: "https://t.me/FakeBot/startapp" }],
			reply_markup: { inline_keyboard: [[{ text: "Launch", web_app: { url: "https://evil.xyz" } }]] },
		};
		const benignReply = makeMsg({
			text: "This seems sus",
			reply_to_message: scamReplyTarget,
			quote: { text: "transitioning to a new group https://evil.xyz" },
		});

		const norm = normalizeMessage(benignReply, ALLOW_HOSTS, ALLOW_HANDLES, ALLOW_CHANNELS, ADMIN_BOTS);
		assert.equal(norm.views.native, "this seems sus");
		assert.equal(norm.urls.length, 0);
		assert.equal(norm.hasButtonPayload, false);
		assert.equal(norm.hasWebApp, false);
		assert.equal(norm.hasNonAllowlistedButton, false);
		assert.equal(norm.hasNonAllowlistedUrl, false);
		assert.equal(norm.hasNonAllowlistedTelegramHandle, false);
	});

	it("flags non-allowlisted external_reply, extracts its link_preview_options.url, and exempts ALLOW_CHANNEL_IDS", () => {
		const evilExt = makeMsg({
			text: "Look at this",
			external_reply: {
				chat: { id: -100999888777, type: "channel" },
				message_id: 5,
				link_preview_options: { url: "https://evil.xyz/phish" },
			},
		});
		const normEvil = normalizeMessage(evilExt, ALLOW_HOSTS, ALLOW_HANDLES, ALLOW_CHANNELS, ADMIN_BOTS);
		assert.equal(normEvil.hasNonAllowlistedExternalReply, true);
		assert.equal(normEvil.hasNonAllowlistedUrl, true);
		assert.equal(normEvil.urls.length, 1);
		assert.equal(normEvil.urls[0].host, "evil.xyz");

		const newsExt = makeMsg({
			text: "Release notes",
			external_reply: {
				origin: { type: "channel", chat: { id: NEWS_CHANNEL, type: "channel" } },
				message_id: 12,
				link_preview_options: { url: "https://evil.xyz/promo" },
			},
		});
		const normNews = normalizeMessage(newsExt, ALLOW_HOSTS, ALLOW_HANDLES, ALLOW_CHANNELS, ADMIN_BOTS);
		assert.equal(normNews.hasNonAllowlistedExternalReply, false);
		assert.equal(normNews.hasNonAllowlistedUrl, false);
		assert.equal(normNews.urls.length, 0);
	});

	it("detects via_bot, button flags, handle flags, and folds sender display name", () => {
		const msg = makeMsg({
			from: { id: 555, first_name: "D\u0430ryl", last_name: "Denson" },
			text: "Click",
			via_bot: { id: 8888, is_bot: true, username: "InlineScamBot" },
			reply_markup: {
				inline_keyboard: [[{ text: "Verify Now", web_app: { url: "https://t.me/FakeBot/startapp" } }]],
			},
		});
		const norm = normalizeMessage(msg, ALLOW_HOSTS, ALLOW_HANDLES, ALLOW_CHANNELS, ADMIN_BOTS);
		assert.equal(norm.hasNonAllowlistedViaBot, true);
		assert.equal(norm.hasButtonPayload, true);
		assert.equal(norm.hasWebApp, true);
		assert.equal(norm.hasNonAllowlistedButton, true);
		assert.equal(norm.hasNonAllowlistedUrl, true);
		assert.equal(norm.hasNonAllowlistedTelegramHandle, true);
		assert.deepEqual(norm.buttonTexts, ["Verify Now"]);
		assert.equal(norm.senderNameNative, "d\u0430ryl denson");
		assert.equal(norm.senderNameFolded, "daryl denson");

		const roseVia = makeMsg({
			text: "Welcome",
			via_bot: { id: ROSE_ID, is_bot: true, username: "MissRose_bot" },
		});
		const normRose = normalizeMessage(roseVia, ALLOW_HOSTS, ALLOW_HANDLES, ALLOW_CHANNELS, ADMIN_BOTS);
		assert.equal(normRose.hasNonAllowlistedViaBot, false);
	});
});

describe("matchTerm", () => {
	it("enforces Unicode word boundaries and CJK substring matching", () => {
		assert.equal(matchTerm("happy", "app"), false);
		assert.equal(matchTerm("launch the app!", "app"), true);
		assert.equal(matchTerm("это скам?", "это"), true);
		assert.equal(matchTerm("مجموعة جديدة", "جديدة"), true);
		assert.equal(matchTerm("c'est un café!", "café"), true);
		assert.equal(matchTerm("यह समूह नए ग्रुप में जा रहा है", "समूह"), true);
		assert.equal(matchTerm("यह समूह नए ग्रुप में जा रहा है", "ज"), false);
		assert.equal(matchTerm("本群已迁移至新群点击加入", "新群", true), true);
		assert.equal(matchTerm("regex (foo)+?", "(foo)+?"), true);
	});
});
