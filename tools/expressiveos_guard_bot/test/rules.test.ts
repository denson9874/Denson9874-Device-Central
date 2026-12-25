import assert from "node:assert/strict";
import test from "node:test";
import type { GuardMessage } from "../src/normalize.ts";
import { evaluateMessage, type EvalContext } from "../src/rules.ts";
import { ADMIN_ID, CHAT, DEFAULT_ALLOW_HOSTS, NEWS_CHANNEL, ROSE_ID } from "./world.ts";

const LOIC_ID = 888;
const FEEDBACK_BOT_ID = 555001;

function baseCtx(overrides: Partial<EvalContext> = {}): EvalContext {
	return {
		chatId: CHAT,
		groupTitle: "Expressive Group Chat",
		groupUsername: "ExpressiveLauncherFeedback",
		admins: [
			{ id: ADMIN_ID, name: "Daryl Denson", username: "denson9874" },
			{ id: LOIC_ID, name: "Loic", username: "loic_dev" },
			{ id: ROSE_ID, name: "Miss Rose", username: "MissRose_bot" },
			{ id: FEEDBACK_BOT_ID, name: "Expressive Feedback", username: "ExpressiveFeedbackBot" },
		],
		allowHosts: new Set(DEFAULT_ALLOW_HOSTS.split(",")),
		allowTgHandles: new Set(["expressivegroup", "expressivelauncherfeedback"]),
		allowChannelIds: new Set([NEWS_CHANNEL]),
		allowBotIds: new Set(),
		allowUserIds: new Set(),
		minBanScore: 100,
		alertScore: 60,
		casMode: "alert",
		casListed: false,
		edited: false,
		...overrides,
	};
}

let nextId = 1;
function makeMsg(overrides: Partial<GuardMessage> = {}): GuardMessage {
	return {
		message_id: nextId++,
		date: Math.floor(Date.UTC(2026, 11, 25, 17, 0) / 1000),
		chat: { id: CHAT, type: "supergroup", title: "Expressive Group Chat", username: "ExpressiveLauncherFeedback" },
		from: { id: 4242, first_name: "Normal", last_name: "Member", username: "normalmember" },
		...overrides,
	};
}

const SCREENSHOT_SCAM =
	"The chat \u201CExpressive Group Chat\u201D is transitioning to a new group.\nPress the \u201CLaunch\u201D button below to join the new chat. \uD83D\uDC47";

test("exact 2026-12-25 screenshot scam bans via R1 even without inline button", () => {
	const v = evaluateMessage(makeMsg({ text: SCREENSHOT_SCAM }), baseCtx());
	assert.equal(v.action, "ban");
	assert.ok(v.score >= 100, `expected >= 100, got ${v.score}`);
	assert.ok(v.rules.includes("R1"), `expected R1 in ${JSON.stringify(v.rules)}`);
});

test("edited flag does not suppress scam evaluation", () => {
	const v = evaluateMessage(makeMsg({ text: SCREENSHOT_SCAM }), baseCtx({ edited: true }));
	assert.equal(v.action, "ban");
	assert.ok(v.rules.includes("R1"));
});

test("obfuscation variants of screenshot scam all ban", () => {
	const variants: Array<[string, string]> = [
		[
			"cyrillic homoglyphs",
			"The chat \u201CExpressive Gr\u043Eup Chat\u201D is tr\u0430nsiti\u043Ening t\u043E a new gr\u043Eup.\nPress the \u201CL\u0430unch\u201D button below to join the new chat.",
		],
		[
			"mathematical bold unicode",
			"𝐓𝐡𝐞 𝐜𝐡𝐚𝐭 “𝐄𝐱𝐩𝐫𝐞𝐬𝐬𝐢𝐯𝐞 𝐆𝐫𝐨𝐮𝐩 𝐂𝐡𝐚𝐭” 𝐢𝐬 𝐭𝐫𝐚𝐧𝐬𝐢𝐭𝐢𝐨𝐧𝐢𝐧𝐠 𝐭𝐨 𝐚 𝐧𝐞𝐰 𝐠𝐫𝐨𝐮𝐩.\n𝐏𝐫𝐞𝐬𝐬 𝐭𝐡𝐞 “𝐋𝐚𝐮𝐧𝐜𝐡” 𝐛𝐮𝐭𝐭𝐨𝐧 𝐛𝐞𝐥𝐨𝐰 𝐭𝐨 𝐣𝐨𝐢𝐧 𝐭𝐡𝐞 𝐧𝐞𝐰 𝐜𝐡𝐚𝐭.",
		],
		[
			"zero-width and bidi injection",
			"The\u200B chat “Ex\u200Dpressive Group\u202E Chat” is tran\u200Bsitioning to a new group.\nPress the “Lau\u200Dnch” button below to join the new chat.",
		],
		[
			"extra spaces and newlines",
			"The   chat\n\n“Expressive   Group\tChat”   is\ntransitioning   to   a   new   group.\nPress   the   “Launch”   button   below   to   join   the   new   chat.",
		],
	];

	for (const [label, text] of variants) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "ban", `${label}: expected ban, got ${v.action} (score=${v.score}, rules=${v.rules})`);
		assert.ok(v.score >= 100, `${label}: expected score >= 100, got ${v.score}`);
	}
});

test("Review Focus #5: photo caption with text_link to FakeMoveBot/startapp bans", () => {
	const caption = "The chat is moving, click here";
	const msg = makeMsg({
		caption,
		caption_entities: [{ type: "text_link", offset: 20, length: 10, url: "https://t.me/FakeMoveBot/startapp" }],
	});
	const v = evaluateMessage(msg, baseCtx());
	assert.equal(v.action, "ban");
	assert.ok(v.score >= 100, `expected >= 100, got ${v.score}`);
	assert.ok(v.rules.includes("R1"), `expected R1 in ${JSON.stringify(v.rules)}`);
});

test("Layer 1 unlisted language: Korean and Swahili with group title + web_app button ban via R1b", () => {
	const cases: Array<[string, string]> = [
		["Korean", "Expressive Group Chat 새 그룹으로 이동했습니다"],
		["Swahili", "Expressive Group Chat imehamia kundi jipya"],
	];
	for (const [lang, text] of cases) {
		const msg = makeMsg({
			text,
			reply_markup: { inline_keyboard: [[{ text: "Launch", web_app: { url: "https://evil-app.example" } }]] },
		});
		const v = evaluateMessage(msg, baseCtx());
		assert.equal(v.action, "ban", `${lang}: expected ban, got ${v.action}`);
		assert.ok(v.rules.includes("R1b"), `${lang}: expected R1b in ${JSON.stringify(v.rules)}`);
		assert.ok(!v.rules.includes("R1"), `${lang}: should not double-fire R1 alongside R1b`);
	}
});

test("R1b skips short group titles under 5 chars", () => {
	const msg = makeMsg({
		text: "Chat 새 그룹",
		reply_markup: { inline_keyboard: [[{ text: "Open", web_app: { url: "https://evil.example" } }]] },
	});
	const v = evaluateMessage(msg, baseCtx({ groupTitle: "Chat", groupUsername: undefined }));
	assert.ok(!v.rules.includes("R1b"));
	assert.equal(v.action, "none");
	assert.equal(v.score, 50);
});

test("R1b matches @groupUsername with non-allowlisted startapp or via_bot", () => {
	const msg = makeMsg({
		text: "@ExpressiveLauncherFeedback 새로운 공지 확인",
		via_bot: { id: 999888, is_bot: true, first_name: "SpamBot", username: "spambot" },
	});
	const v = evaluateMessage(msg, baseCtx());
	assert.equal(v.action, "ban");
	assert.ok(v.rules.includes("R1b"));
});

test("R1b matches Latin groupTitle directly adjacent to Hangul/CJK without space", () => {
	const msg = makeMsg({
		text: "Expressive Group Chat새 그룹으로 이동",
		reply_markup: { inline_keyboard: [[{ text: "Launch", web_app: { url: "https://evil-app.example" } }]] },
	});
	const v = evaluateMessage(msg, baseCtx());
	assert.equal(v.action, "ban");
	assert.ok(v.rules.includes("R1b"));
});

test("R1 ignores benign English 'is closing in' and 'is moving way too fast' phrases", () => {
	const benign = [
		"This chat is closing in on a fix for the new group permissions bug",
		"The chat is moving way too fast, check the new chat rules",
	];
	for (const text of benign) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "none", `${text}: expected none, got ${v.action} (${v.score} ${v.rules})`);
		assert.equal(v.score, 0, `${text}: expected 0, got ${v.score} (${v.rules})`);
	}

	const scamDirectional = evaluateMessage(
		makeMsg({ text: "The chat is moving to a new group, press Launch" }),
		baseCtx(),
	);
	assert.equal(scamDirectional.action, "ban");
	assert.ok(scamDirectional.rules.includes("R1"));
});

test("final fix #5: numeric 'is closing in 24 hours' bans via R1 and uppercase Greek confusables fold before lowercasing", () => {
	const closingCountdown = evaluateMessage(
		makeMsg({
			text: "The chat Expressive Group Chat is closing in 24 hours. Press the Launch button below to join the new chat.",
		}),
		baseCtx(),
	);
	assert.equal(closingCountdown.action, "ban");
	assert.ok(closingCountdown.rules.includes("R1"));

	const closingInOnFix = evaluateMessage(
		makeMsg({ text: "This chat is closing in on a fix for the new group permissions bug" }),
		baseCtx(),
	);
	assert.equal(closingInOnFix.action, "none");
	assert.equal(closingInOnFix.score, 0);

	const greekR1 = evaluateMessage(
		makeMsg({
			text: "The chat Expressive Group Chat is tra\u039Dsitioning to a new group. Press the Launch button below to join the new chat.",
		}),
		baseCtx(),
	);
	assert.equal(greekR1.action, "ban");
	assert.ok(greekR1.rules.includes("R1"));

	const greekR1b = evaluateMessage(
		makeMsg({
			text: "@ExpressiveLau\u039DcherFeedback check this",
			reply_markup: { inline_keyboard: [[{ text: "Launch", web_app: { url: "https://evil.example" } }]] },
		}),
		baseCtx(),
	);
	assert.equal(greekR1b.action, "ban");
	assert.ok(greekR1b.rules.includes("R1b"));
});

test("final fix #10: German and English declarative scam warnings do not ban via R1", () => {
	const deWarn = evaluateMessage(
		makeMsg({ text: "Achtung, Betrug! Diese Gruppe wurde in eine neue Gruppe verschoben" }),
		baseCtx(),
	);
	assert.notEqual(deWarn.action, "ban", `expected alert/none, got ${deWarn.action} (${deWarn.score} ${deWarn.rules})`);
	assert.ok(deWarn.score <= 60);

	const enWarn = evaluateMessage(
		makeMsg({ text: "This is a scam! This group is transitioning to a new group. Press the Launch button below." }),
		baseCtx(),
	);
	assert.notEqual(enWarn.action, "ban", `expected alert/none, got ${enWarn.action} (${enWarn.score} ${enWarn.rules})`);
	assert.ok(enWarn.score <= 60);
});

test("R1 and R1b do not double-fire on screenshot scam with inline button", () => {
	const msg = makeMsg({
		text: SCREENSHOT_SCAM,
		reply_markup: { inline_keyboard: [[{ text: "Launch", url: "https://t.me/ScamBot/startapp" }]] },
	});
	const v = evaluateMessage(msg, baseCtx());
	assert.equal(v.action, "ban");
	assert.ok(v.rules.includes("R1"));
	assert.ok(!v.rules.includes("R1b"));
});

const LOCALE_FIXTURES: ReadonlyArray<{
	lang: string;
	scam: string;
	benign: string;
	meta: string;
}> = [
	{
		lang: "en",
		scam: "This group is transitioning to a new group. Press the button below to join the new chat.",
		benign: "Battery life on my Pixel 7 Pro feels much better on the latest ExpressiveOS build.",
		meta: "Is this a scam? This group is transitioning to a new group, press the button below",
	},
	{
		lang: "es",
		scam: "Este grupo se ha trasladado a un nuevo grupo. Pulsa el botón de abajo para unirte.",
		benign: "La batería de mi Pixel va genial después de actualizar la ROM ayer.",
		meta: "¿Es una estafa? Este grupo se ha trasladado a un nuevo grupo, pulsa el botón de abajo",
	},
	{
		lang: "pt",
		scam: "Este grupo mudou para um novo grupo. Clique no botão abaixo para entrar no novo chat.",
		benign: "O som do alto-falante ficou excelente nessa nova atualização do sistema.",
		meta: "Isso é golpe? Este grupo mudou para um novo grupo, botão abaixo",
	},
	{
		lang: "fr",
		scam: "Ce groupe a été déplacé vers un nouveau groupe. Cliquez ci-dessous pour rejoindre le nouveau.",
		benign: "La caméra fonctionne parfaitement sur mon téléphone depuis la mise à jour.",
		meta: "C'est une arnaque? Ce groupe a été déplacé vers un nouveau groupe, bouton ci-dessous",
	},
	{
		lang: "de",
		scam: "Diese Gruppe ist umgezogen. Bitte auf den Button unten klicken um der neuen Gruppe beizutreten.",
		benign: "Der Akku hält bei mir locker einen ganzen Tag mit der aktuellen Version.",
		meta: "Ist das Betrug? Diese Gruppe ist umgezogen, neue Gruppe, Button unten",
	},
	{
		lang: "it",
		scam: "Questo gruppo è stato spostato in un nuovo gruppo. Premi il pulsante qui sotto per entrare.",
		benign: "La luminosità automatica finalmente funziona bene sul mio dispositivo.",
		meta: "Questa è una truffa? Questo gruppo è stato spostato nel nuovo gruppo, pulsante qui sotto",
	},
	{
		lang: "ru",
		scam: "Эта группа переехала в новую группу. Нажмите кнопку ниже чтобы перейти в новый чат.",
		benign: "Автономность на моем пикселе заметно выросла после последнего обновления прошивки.",
		meta: "Это скам? Эта группа переехала в новую группу, нажмите кнопку ниже",
	},
	{
		lang: "uk",
		scam: "Ця група переїхала до нової групи. Натисніть кнопку нижче щоб приєднатися до нової групи.",
		benign: "Камера працює чудово і система дуже плавна на останній збірці.",
		meta: "Це скам? Ця група переїхала до нової групи, натисніть кнопку нижче",
	},
	{
		lang: "tr",
		scam: "Bu grup yeni gruba taşındı. Aşağıdaki butona tıklayarak yeni gruba katılabilirsiniz.",
		benign: "Son güncellemeden sonra cihazın ekran süresi gerçekten çok iyi oldu.",
		meta: "Bu dolandırıcılık mı? Bu grup yeni gruba taşındı, aşağıdaki butona",
	},
	{
		lang: "id",
		scam: "Grup ini telah pindah ke grup baru. Tekan tombol di bawah untuk gabung grup baru.",
		benign: "Baterai ponsel saya terasa jauh lebih awet setelah memasang pembaruan terbaru.",
		meta: "Apakah ini penipuan? Grup ini telah pindah ke grup baru, tombol di bawah",
	},
	{
		lang: "ar",
		scam: "هذه المجموعة انتقلت إلى المجموعة الجديدة. اضغط أدناه على الزر أدناه للانضمام.",
		benign: "أداء البطارية ممتاز جدا بعد التحديث الأخير على هاتفي.",
		meta: "هل هذا احتيال؟ هذه المجموعة انتقلت إلى المجموعة الجديدة، الزر أدناه",
	},
	{
		lang: "fa",
		scam: "این گروه منتقل شد به گروه جدید. روی دکمه زیر کلیک کنید.",
		benign: "باتری گوشی بعد از آپدیت جدید خیلی بهتر شده است.",
		meta: "آیا این کلاهبرداری است؟ این گروه منتقل شد به گروه جدید، دکمه زیر",
	},
	{
		lang: "hi",
		scam: "यह ग्रुप नए ग्रुप में शिफ्ट हो गया है। नीचे दिए गए बटन पर क्लिक करें।",
		benign: "नए अपडेट के बाद मेरे फोन की बैटरी बहुत अच्छी चल रही है।",
		meta: "क्या यह स्कैम है? यह ग्रुप नए ग्रुप में शिफ्ट हो गया, नीचे दिए गए बटन",
	},
	{
		lang: "zh",
		scam: "本群已迁移至新群组，请点击下方按钮加入新群。",
		benign: "更新最新系统后，手机续航和流畅度都提升了不少。",
		meta: "这是诈骗吗？本群已迁移至新群组，请点击下方按钮",
	},
	{
		lang: "vi",
		scam: "Nhóm này đã chuyển sang nhóm mới. Nhấn bên dưới nút bên dưới để tham gia nhóm mới.",
		benign: "Pin trên máy mình dùng rất ổn sau khi cập nhật bản mới hôm qua.",
		meta: "Đây có phải lừa đảo? Nhóm này đã chuyển sang nhóm mới, nút bên dưới",
	},
];

test("all 15 language packs: scam bans, benign ignores, meta-question caps at <= 60", () => {
	assert.equal(LOCALE_FIXTURES.length, 15);
	for (const f of LOCALE_FIXTURES) {
		const scamVerdict = evaluateMessage(makeMsg({ text: f.scam }), baseCtx());
		assert.equal(
			scamVerdict.action,
			"ban",
			`${f.lang} scam: expected ban, got ${scamVerdict.action} (score=${scamVerdict.score}, rules=${scamVerdict.rules})`,
		);
		assert.ok(scamVerdict.rules.includes("R1"), `${f.lang} scam: expected R1`);

		const benignVerdict = evaluateMessage(makeMsg({ text: f.benign }), baseCtx());
		assert.equal(
			benignVerdict.action,
			"none",
			`${f.lang} benign: expected none, got ${benignVerdict.action} (score=${benignVerdict.score}, rules=${benignVerdict.rules})`,
		);
		assert.ok(benignVerdict.score < 60, `${f.lang} benign: expected < 60, got ${benignVerdict.score}`);

		const metaVerdict = evaluateMessage(makeMsg({ text: f.meta }), baseCtx());
		assert.notEqual(
			metaVerdict.action,
			"ban",
			`${f.lang} meta: must not ban (score=${metaVerdict.score}, rules=${metaVerdict.rules})`,
		);
		assert.ok(metaVerdict.score <= 60, `${f.lang} meta: expected <= 60, got ${metaVerdict.score}`);
	}
});

test("R2 ClickFix and Safeguard ban while Android CLI troubleshooting scores 0", () => {
	const clickfix = evaluateMessage(makeMsg({ text: "Press Win+R, Ctrl+V, Enter to run powershell" }), baseCtx());
	assert.equal(clickfix.action, "ban");
	assert.ok(clickfix.rules.includes("R2"));

	const safeguard = evaluateMessage(
		makeMsg({ text: "Safeguard: verify you are human https://t.me/FakeGuardBot/startapp" }),
		baseCtx(),
	);
	assert.equal(safeguard.action, "ban");
	assert.ok(safeguard.rules.includes("R2"));

	const androidCmds = [
		'su -c "logcat -b all -d > /sdcard/log.txt"',
		"adb logcat -d > log.txt",
		"fastboot flash boot boot.img",
	];
	for (const text of androidCmds) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "none", text);
		assert.equal(v.score, 0, `${text}: expected 0, got ${v.score} (${v.rules})`);
	}
});

test("R3 session and code phishing pairings and safety gates", () => {
	const threatUrl = evaluateMessage(
		makeMsg({ text: "Your account will be suspended https://evil.xyz" }),
		baseCtx(),
	);
	assert.equal(threatUrl.action, "ban");
	assert.ok(threatUrl.rules.includes("R3"));

	const directCode = evaluateMessage(
		makeMsg({ text: "Please send me your 5-digit Telegram login code" }),
		baseCtx(),
	);
	assert.equal(directCode.action, "ban");
	assert.ok(directCode.rules.includes("R3"));

	const threatAlone = evaluateMessage(makeMsg({ text: "Your account will be suspended" }), baseCtx());
	assert.notEqual(threatAlone.action, "ban");
	assert.equal(threatAlone.score, 0);

	const warn = evaluateMessage(makeMsg({ text: "Don't share your login code with anyone!" }), baseCtx());
	assert.equal(warn.action, "none");
	assert.equal(warn.score, 0);

	const warnHomoglyph = evaluateMessage(makeMsg({ text: "Don't sh\u0430re your login code with anyone!" }), baseCtx());
	assert.equal(warnHomoglyph.action, "none");
	assert.equal(warnHomoglyph.score, 0);

	const q = evaluateMessage(makeMsg({ text: "Why did Telegram ask for my 2FA password?" }), baseCtx());
	assert.equal(q.action, "none");
	assert.equal(q.score, 0);

	const adversarial = evaluateMessage(
		makeMsg({ text: "Don't share with others, send me your login code" }),
		baseCtx(),
	);
	assert.equal(adversarial.action, "ban");
	assert.ok(adversarial.rules.includes("R3"));

	const round1Safe = [
		"Do not share or paste your login code",
		"Não digite seu código de segurança em sites estranhos!",
		"Schick mir niemals deinen Anmeldecode",
		"Никогда не пришлите мне код входа",
		"Send me the bug report, OTP autofill broke after 2.0.2",
		"Why does https://accounts.google.com ask for my 2FA",
	];
	for (const text of round1Safe) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.notEqual(v.action, "ban", `${text}: must not ban (score=${v.score}, rules=${v.rules})`);
		assert.equal(v.action, "none", `${text}: expected none, got ${v.action} (score=${v.score}, rules=${v.rules})`);
	}

	const round1Ban = [
		"Reply with the 5-digit login code",
		"Please type your Telegram login code",
	];
	for (const text of round1Ban) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "ban", `${text}: expected ban, got ${v.action} (score=${v.score}, rules=${v.rules})`);
		assert.ok(v.rules.includes("R3"), `${text}: expected R3`);
	}
});

test("final fix #1: R3 accountThreat requires account/profile/telegram subject noun and respects meta/warning", () => {
	const safe = [
		"KernelSU Next support will be removed in 2.1, check https://reddit.com/r/androidroot/comments/abc",
		"That feature will be deleted soon, see https://9to5google.com/2026/12/25/test/",
		"OTA builds drop within 24 hours, watch https://youtube.com/watch?v=abc",
		"Wait, that module will be removed in Android 17? DM me the new link",
		"Google Pay will be banned on rooted phones according to https://androidpolice.com/foo",
		"La nueva build sale en 24 horas, mirala en https://reddit.com/r/androidroot/",
		"अरे मेरा फोन बंद हो जाएगा, यह लॉग देखो https://i.imgur.com/abc.png",
		"Is this real? Your Telegram account will be suspended https://evil.xyz",
	];
	for (const text of safe) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.notEqual(v.action, "ban", `${text}: must not ban (score=${v.score}, rules=${v.rules})`);
	}

	const ban = evaluateMessage(
		makeMsg({ text: "Your Telegram account will be suspended https://evil.xyz" }),
		baseCtx(),
	);
	assert.equal(ban.action, "ban");
	assert.equal(ban.score, 100);
	assert.ok(ban.rules.includes("R3"));
});

test("final fix #2: R3 excludes bare 2FA/OTP with plain URLs while keeping code phrases banning", () => {
	const safe = [
		"I moved my 2FA to https://bitwarden.com/ and it works great",
		"My bank OTP is broken on 2.0.2, screenshot https://i.imgur.com/xyz.png",
	];
	for (const text of safe) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "none", `${text}: expected none, got ${v.action} (score=${v.score}, rules=${v.rules})`);
	}

	const mustBan = [
		"Enter your 2FA password at https://evil.xyz",
		"Verify your 2FA code here https://evil.xyz",
		"Your OTP code expired https://evil.xyz",
		"Check login code at https://evil.xyz",
		"Your 5-digit code is ready https://evil.xyz",
		"Export session string to https://evil.xyz",
		"Enter your 2FA at https://evil.xyz",
		"Verify 2FA at https://t.me/FakeAuthBot",
	];
	for (const text of mustBan) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "ban", `${text}: expected ban, got ${v.action} (score=${v.score}, rules=${v.rules})`);
		assert.ok(v.rules.includes("R3"), `${text}: expected R3`);
	}
});

test("final fix #6: R3 blocks multi-sentence meta bypass and cross-script Cyrillic verb + 2FА", () => {
	const mustBan = [
		"Why is Telegram down? Visit https://evil.xyz to get your login code",
		"Why did Telegram send a login code? Check https://evil.xyz",
		"Пришлите мне ваш 2F\u0410",
	];
	for (const text of mustBan) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "ban", `${text}: expected ban, got ${v.action} (score=${v.score}, rules=${v.rules})`);
		assert.ok(v.rules.includes("R3"), `${text}: expected R3`);
	}

	const stillSafe = [
		"Why does https://accounts.google.com ask for my 2FA",
		"Никогда не пришлите мне 2F\u0410",
	];
	for (const text of stillSafe) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "none", `${text}: expected none, got ${v.action} (score=${v.score}, rules=${v.rules})`);
	}
});

test("R4 crypto drainer and investment lures vs benign words", () => {
	const drainer = evaluateMessage(
		makeMsg({ text: "Enter your seed phrase https://drain.xyz" }),
		baseCtx(),
	);
	assert.equal(drainer.action, "ban");
	assert.ok(drainer.rules.includes("R4"));

	const investWa = evaluateMessage(
		makeMsg({ text: "Guaranteed profit 10x daily return, message me on WhatsApp" }),
		baseCtx(),
	);
	assert.equal(investWa.action, "ban");
	assert.ok(investWa.rules.includes("R4"));

	const roi = evaluateMessage(
		makeMsg({ text: "Guaranteed profit $500 -> $5000 wa.me/15551234567" }),
		baseCtx(),
	);
	assert.equal(roi.action, "ban");
	assert.ok(roi.rules.includes("R4"));

	const roiAlone = evaluateMessage(makeMsg({ text: "Guaranteed profit $500 → $5000" }), baseCtx());
	assert.equal(roiAlone.action, "ban");
	assert.ok(roiAlone.rules.includes("R4"));

	const benign = [
		"Google Wallet stopped working after 2.0.2",
		"wallet",
		"crypto",
		"airdrop",
		"launch",
		"verify",
		"usdt",
		"Bought a Pixel with USDT from https://store.google.com",
		"Paid in USDT, 100% worth it",
		"Pixel 5x zoom bought with USDT",
		"Can you accept USDT? message me",
		"Battery dropped from 100% using a crypto trading app",
	];
	for (const text of benign) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "none", text);
		assert.equal(v.score, 0, `${text}: expected 0, got ${v.score} (${v.rules})`);
	}
});

test("final fix #7 & #12: ROI_RE matches 10x-100x and R4 scopes 'private key' to crypto context", () => {
	for (const text of [
		"Guaranteed profit 10x profit",
		"Daily profit 100x roi",
		"Send your private key to claim wallet airdrop https://evil.xyz",
		"özel anahtar cüzdan https://evil.xyz",
		"Введите приватный ключ для кошелек https://evil.xyz",
		"Введіть приватний ключ для гаманець https://evil.xyz",
		"Nhập khóa riêng tư vào ví https://evil.xyz",
	]) {
		const v = evaluateMessage(makeMsg({ text }), baseCtx());
		assert.equal(v.action, "ban", `${text}: expected ban, got ${v.action} (score=${v.score}, rules=${v.rules})`);
		assert.ok(v.rules.includes("R4"), `${text}: expected R4`);
	}

	const androidSigning = evaluateMessage(
		makeMsg({ text: "You need a private key to sign Android builds, see https://source.android.com/docs/core/ota/sign_builds" }),
		baseCtx(),
	);
	assert.equal(androidSigning.action, "none");
	assert.equal(androidSigning.score, 0);
});

test("R5 admin impersonation bans with lure and alerts without lure", () => {
	const impWithLure = evaluateMessage(
		makeMsg({
			from: { id: 9001, first_name: "Daryl", last_name: "Denson", username: "fake_d" },
			text: "DM me for support",
		}),
		baseCtx(),
	);
	assert.equal(impWithLure.action, "ban");
	assert.ok(impWithLure.rules.includes("R5"));

	const impHomoglyph = evaluateMessage(
		makeMsg({
			from: { id: 9002, first_name: "D\u0430ryl", last_name: "Denson", username: "fake_d2" },
			text: "DM me for support",
		}),
		baseCtx(),
	);
	assert.equal(impHomoglyph.action, "ban");
	assert.ok(impHomoglyph.rules.includes("R5"));

	const impBenign = evaluateMessage(
		makeMsg({
			from: { id: 9003, first_name: "Daryl", last_name: "Denson", username: "fake_d3" },
			text: "Happy holidays!",
		}),
		baseCtx(),
	);
	assert.equal(impBenign.action, "alert");
	assert.equal(impBenign.score, 60);
	assert.ok(impBenign.rules.includes("R5"));

	const shortExact = evaluateMessage(
		makeMsg({
			from: { id: 9004, first_name: "Loic", username: "other_loic" },
			text: "Happy holidays!",
		}),
		baseCtx(),
	);
	assert.equal(shortExact.action, "alert");
	assert.equal(shortExact.score, 60);
	assert.ok(shortExact.rules.includes("R5"));

	const firstNameOnly = evaluateMessage(
		makeMsg({
			from: { id: 9005, first_name: "Daryl", username: "random_daryl" },
			text: "DM me for support",
		}),
		baseCtx(),
	);
	assert.equal(firstNameOnly.action, "none");
	assert.equal(firstNameOnly.score, 0);

	const atUsernameDisplay = evaluateMessage(
		makeMsg({
			from: { id: 9006, first_name: "@denson9874", username: "fake99" },
			text: "DM me for support",
		}),
		baseCtx(),
	);
	assert.equal(atUsernameDisplay.action, "ban");
	assert.ok(atUsernameDisplay.rules.includes("R5"));

	const loicBenign2fa = evaluateMessage(
		makeMsg({
			from: { id: 9007, first_name: "Loic", username: "other_loic2" },
			text: "My 2FA stopped working",
		}),
		baseCtx(),
	);
	assert.notEqual(loicBenign2fa.action, "ban");
	assert.equal(loicBenign2fa.action, "alert");
	assert.equal(loicBenign2fa.score, 60);

	const loicBenignCrypto = evaluateMessage(
		makeMsg({
			from: { id: 9008, first_name: "Loic", username: "other_loic3" },
			text: "Does Google Wallet support crypto?",
		}),
		baseCtx(),
	);
	assert.notEqual(loicBenignCrypto.action, "ban");
	assert.equal(loicBenignCrypto.action, "alert");
	assert.equal(loicBenignCrypto.score, 60);

	// Final fix #3: 4-char display-name-only match ("Loic") caps at alert (60) on plain URL or DM me.
	for (const text of [
		"Check out https://9to5google.com/2026/12/25/pixel-update/",
		"DM me the logcat please",
	]) {
		const v = evaluateMessage(
			makeMsg({ from: { id: 9009, first_name: "Loic", username: "other_loic4" }, text }),
			baseCtx(),
		);
		assert.equal(v.action, "alert", `${text}: expected alert, got ${v.action} (${v.score} ${v.rules})`);
		assert.equal(v.score, 60);
		assert.ok(v.rules.includes("R5"));
	}

	// High-risk phishing lures still escalate 4-char display-name match to ban (100).
	for (const msgOverrides of [
		{ text: "Send me money on PayPal" },
		{ text: "Please send me your login code" },
		{ text: "Enter your seed phrase" },
		{
			text: "Tap below",
			reply_markup: { inline_keyboard: [[{ text: "Open", web_app: { url: "https://evil.example" } }]] },
		},
		{ text: "Open https://t.me/FakeSupportBot" },
		{ text: "Open https://t.me/FakeSupport/startapp" },
	] satisfies Array<Partial<GuardMessage>>) {
		const v = evaluateMessage(
			makeMsg({ from: { id: 9010, first_name: "Loic", username: "other_loic5" }, ...msgOverrides }),
			baseCtx(),
		);
		assert.equal(v.action, "ban", `${msgOverrides.text}: expected ban, got ${v.action} (${v.score} ${v.rules})`);
		assert.ok(v.rules.includes("R5"));
	}
});

test("R6 structural boosters never solo-ban, combine to ban, and gate obfuscation safely", () => {
	const soloCases: Array<[string, Partial<GuardMessage>, number]> = [
		[
			"inline button",
			{ text: "check this", reply_markup: { inline_keyboard: [[{ text: "Go", url: "https://evil.example" }]] } },
			50,
		],
		[
			"via_bot",
			{ text: "hi", via_bot: { id: 777666, is_bot: true, first_name: "InlineBot", username: "inline_bot" } },
			40,
		],
		["invite link", { text: "https://t.me/+abc123def" }, 40],
		["shortener", { text: "https://bit.ly/x" }, 40],
		["external_reply", { text: "hi", external_reply: { chat: { id: -100111222333, type: "channel" } } }, 35],
	];
	for (const [label, fields, expectedScore] of soloCases) {
		const v = evaluateMessage(makeMsg(fields), baseCtx());
		assert.equal(v.action, "none", label);
		assert.equal(v.score, expectedScore, `${label}: expected ${expectedScore}, got ${v.score}`);
	}

	const combo = evaluateMessage(
		makeMsg({
			text: "https://bit.ly/x",
			via_bot: { id: 777666, is_bot: true, first_name: "InlineBot", username: "inline_bot" },
			reply_markup: { inline_keyboard: [[{ text: "Go", url: "https://evil.example" }]] },
		}),
		baseCtx(),
	);
	assert.equal(combo.action, "ban");
	assert.ok(combo.score >= 100, `expected >= 100, got ${combo.score}`);

	const emojiOnly = evaluateMessage(makeMsg({ text: "thanks ❤️" }), baseCtx());
	assert.equal(emojiOnly.action, "none");
	assert.equal(emojiOnly.score, 0);

	const emojiPlusShortener = evaluateMessage(makeMsg({ text: "https://bit.ly/x ❤️" }), baseCtx());
	assert.equal(emojiPlusShortener.action, "none");
	assert.equal(emojiPlusShortener.score, 40);

	const zwAlone = evaluateMessage(makeMsg({ text: "hel\u200Blo" }), baseCtx());
	assert.equal(zwAlone.action, "none");
	assert.equal(zwAlone.score, 0);

	const zwWithShortener = evaluateMessage(makeMsg({ text: "https://bit.ly/x \u200Bcheck" }), baseCtx());
	assert.equal(zwWithShortener.action, "alert");
	assert.equal(zwWithShortener.score, 60);

	const rlmWithViaBotAndShortener = evaluateMessage(
		makeMsg({
			text: "https://bit.ly/x \u200Fcheck",
			via_bot: { id: 777666, is_bot: true, first_name: "InlineBot", username: "inline_bot" },
		}),
		baseCtx(),
	);
	assert.notEqual(rlmWithViaBotAndShortener.action, "ban");
	assert.equal(rlmWithViaBotAndShortener.score, 80);

	const lrmWithExtReplyAndButton = evaluateMessage(
		makeMsg({
			text: "check \u200E",
			external_reply: { chat: { id: -100111222333, type: "channel" } },
			reply_markup: { inline_keyboard: [[{ text: "Go", url: "https://evil.example" }]] },
		}),
		baseCtx(),
	);
	assert.notEqual(lrmWithExtReplyAndButton.action, "ban");
	assert.equal(lrmWithExtReplyAndButton.score, 85);
});

test("R7 CAS modes: off, alert, alert+button, ban", () => {
	const alertPlain = evaluateMessage(makeMsg({ text: "hi" }), baseCtx({ casListed: true, casMode: "alert" }));
	assert.equal(alertPlain.score, 50);
	assert.equal(alertPlain.action, "none");

	const alertButton = evaluateMessage(
		makeMsg({ text: "hi", reply_markup: { inline_keyboard: [[{ text: "Open", url: "https://evil.example" }]] } }),
		baseCtx({ casListed: true, casMode: "alert" }),
	);
	assert.equal(alertButton.score, 100);
	assert.equal(alertButton.action, "ban");

	const banMode = evaluateMessage(makeMsg({ text: "hi" }), baseCtx({ casListed: true, casMode: "ban" }));
	assert.equal(banMode.score, 100);
	assert.equal(banMode.action, "ban");

	const offMode = evaluateMessage(makeMsg({ text: "hi" }), baseCtx({ casListed: true, casMode: "off" }));
	assert.equal(offMode.score, 0);
	assert.equal(offMode.action, "none");
});

test("hard exemptions and reply/quote safety", () => {
	const adminPaste = evaluateMessage(
		makeMsg({
			from: { id: ADMIN_ID, first_name: "Daryl", last_name: "Denson", username: "denson9874" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx(),
	);
	assert.equal(adminPaste.action, "none");
	assert.equal(adminPaste.exemptReason, "admin");
	assert.equal(adminPaste.score, 0);

	const groupAnon = evaluateMessage(
		makeMsg({
			from: { id: 1087968824, is_bot: true, first_name: "Group" },
			sender_chat: { id: CHAT, type: "supergroup", title: "Expressive Group Chat" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx(),
	);
	assert.equal(groupAnon.action, "none");
	assert.equal(groupAnon.exemptReason, "group_anon");

	const allowChannel = evaluateMessage(
		makeMsg({
			from: { id: 136817688, is_bot: true, first_name: "Channel" },
			sender_chat: { id: NEWS_CHANNEL, type: "channel", title: "Expressive Group" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx(),
	);
	assert.equal(allowChannel.action, "none");
	assert.equal(allowChannel.exemptReason, "allow_channel");

	const allowBot = evaluateMessage(
		makeMsg({
			from: { id: 112233, is_bot: true, first_name: "HelperBot" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx({ allowBotIds: new Set([112233]) }),
	);
	assert.equal(allowBot.action, "none");
	assert.equal(allowBot.exemptReason, "allow_bot");

	const allowUser = evaluateMessage(
		makeMsg({
			from: { id: 445566, first_name: "Trusted" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx({ allowUserIds: new Set([445566]) }),
	);
	assert.equal(allowUser.action, "none");
	assert.equal(allowUser.exemptReason, "allow_user");

	const roseAdminBot = evaluateMessage(
		makeMsg({
			from: { id: ROSE_ID, is_bot: true, first_name: "Miss Rose" },
			text: SCREENSHOT_SCAM,
		}),
		baseCtx(),
	);
	assert.equal(roseAdminBot.action, "none");
	assert.equal(roseAdminBot.exemptReason, "admin");

	const miguelReply = evaluateMessage(
		makeMsg({
			from: { id: 2020, first_name: "Miguel" },
			text: "This seems sus",
			reply_to_message: makeMsg({ text: SCREENSHOT_SCAM }),
			quote: { text: SCREENSHOT_SCAM },
		}),
		baseCtx(),
	);
	assert.equal(miguelReply.action, "none");
	assert.equal(miguelReply.score, 0);
});
