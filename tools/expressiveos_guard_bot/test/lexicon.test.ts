import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
	hasMetaOrWarning,
	LOCALE_PACKS,
	matchSlot,
	type LexiconSlot,
	type LocaleCode,
} from "../src/lexicon.ts";
import { normalizeText } from "../src/normalize.ts";

const EXPECTED_LOCALES: readonly LocaleCode[] = [
	"en",
	"es",
	"pt",
	"fr",
	"de",
	"it",
	"ru",
	"uk",
	"tr",
	"id",
	"ar",
	"fa",
	"hi",
	"zh",
	"vi",
];

const EXPECTED_SLOTS: readonly LexiconSlot[] = [
	"groupPronouns",
	"migrationVerb",
	"newGroupNoun",
	"launchCta",
	"verificationLure",
	"codePhishNoun",
	"requestVerb",
	"accountThreat",
	"seedPhrase",
	"investmentLure",
	"contactLure",
	"adminLure",
	"metaQuestion",
	"safetyWarning",
];

const ALLOWED_SHORT_ACRONYMS = new Set(["dm", "pm", "2fa", "wa", "tg"]);

const FORBIDDEN_BARE_WORDS = new Set([
	"crypto",
	"wallet",
	"launch",
	"group",
	"chat",
	"verify",
	"root",
	"adb",
	"log",
	"update",
	"install",
	"rom",
	"pixel",
	"airdrop",
	"code",
]);

interface LocaleFixture {
	locale: LocaleCode;
	scam: string;
	metaNoQuestionMark: string;
	benign: string;
}

const LOCALE_FIXTURES: readonly LocaleFixture[] = [
	{
		locale: "en",
		scam: 'This group has moved to our new group, press the "launch" button below to join.',
		metaNoQuestionMark: "Wait, is this a scam or fake group",
		benign: "Just flashed the new Pixel 9 Pro ROM update via adb sideload and rooted with Magisk.",
	},
	{
		locale: "es",
		scam: "Este grupo se ha trasladado al nuevo grupo, pulsa el botón de abajo para unirte.",
		metaNoQuestionMark: "Oigan esto es una estafa o grupo falso",
		benign: "Acabo de actualizar mi Pixel 8 con la última compilación y funciona perfecto con root.",
	},
	{
		locale: "pt",
		scam: "Este grupo foi movido para o novo grupo, clique no botão abaixo para entrar.",
		metaNoQuestionMark: "Pessoal isso é golpe ou grupo falso",
		benign: "Instalei a nova ROM no meu Pixel 7 usando adb e a bateria melhorou muito.",
	},
	{
		locale: "fr",
		scam: "Ce groupe a été déplacé vers le nouveau groupe, cliquez sur le bouton ci-dessous.",
		metaNoQuestionMark: "Attention c'est une arnaque ne cliquez pas",
		benign: "Je viens d'installer la mise à jour sur mon Pixel 8 Pro via adb sans problème.",
	},
	{
		locale: "de",
		scam: "Diese Gruppe wurde in eine neue Gruppe verschoben, klicke auf den Button unten.",
		metaNoQuestionMark: "Ist das ein Betrug oder eine echte Nachricht",
		benign: "Habe das neue ROM-Update auf meinem Pixel 9 installiert und die Logs per adb geprüft.",
	},
	{
		locale: "it",
		scam: "Questo gruppo è stato spostato nel nuovo gruppo, premi il pulsante qui sotto.",
		metaNoQuestionMark: "Ragazzi questa è una truffa non cliccate",
		benign: "Ho aggiornato il mio Pixel 8 Pro con adb sideload e il bootloader è a posto.",
	},
	{
		locale: "ru",
		scam: "Эта группа переехала в новую группу, нажмите кнопку ниже чтобы перейти.",
		metaNoQuestionMark: "Ребят это скам и фейковая группа не переходите",
		benign: "Поставил свежую прошивку на Pixel 8 через adb, всё работает плавно на 120 Гц.",
	},
	{
		locale: "uk",
		scam: "Ця група переїхала до нової групи, натисніть кнопку нижче щоб приєднатися.",
		metaNoQuestionMark: "Хто знає це скам чи справжнє повідомлення",
		benign: "Оновив прошивку на своєму Pixel 9 через adb, автономність стала кращою.",
	},
	{
		locale: "tr",
		scam: "Bu grup yeni gruba taşındı, katılmak için aşağıdaki butona tıklayın.",
		metaNoQuestionMark: "Arkadaşlar bu dolandırıcılık mı sakın tıklamayın",
		benign: "Pixel 8 Pro cihazıma adb ile yeni ROM yükledim ve root sorunsuz çalışıyor.",
	},
	{
		locale: "id",
		scam: "Grup ini telah pindah ke grup baru, tekan tombol di bawah untuk bergabung.",
		metaNoQuestionMark: "Hati-hati ini penipuan jangan klik tautannya",
		benign: "Baru saja flash ROM terbaru di Pixel 7 lewat adb dan sinyal 5G aman.",
	},
	{
		locale: "ar",
		scam: "تم نقل هذه المجموعة إلى مجموعة جديدة، اضغط على الزر أدناه للانضمام.",
		metaNoQuestionMark: "يا شباب هذا احتيال لا تضغطوا على الرابط",
		benign: "قمت بتثبيت التحديث الجديد على هاتف بيكسل عبر adb ويعمل بسلاسة.",
	},
	{
		locale: "fa",
		scam: "این گروه به گروه جدید انتقال‌یافته است، روی دکمه زیر کلیک کنید تا عضو شوید.",
		metaNoQuestionMark: "دوستان این کلاهبرداری است روی لینک نزنید",
		benign: "رام جدید را روی گوشی پیکسل با adb نصب کردم و خیلی روان کار می‌کند.",
	},
	{
		locale: "hi",
		scam: "यह ग्रुप नए ग्रुप में स्थानांतरित हो गया है, जुड़ने के लिए नीचे दिए गए बटन पर क्लिक करें।",
		metaNoQuestionMark: "भाई यह स्कैम है लिंक पर क्लिक मत करना",
		benign: "मैंने अपने पिक्सेल फोन में adb से नया अपडेट इंस्टॉल किया और बैटरी बढ़िया चल रही है।",
	},
	{
		locale: "zh",
		scam: "本群已迁移至新群组，请点击下方按钮加入新群。",
		metaNoQuestionMark: "大家注意这是诈骗链接千万别点",
		benign: "刚用 adb 给 Pixel 9 刷了最新系统包，流畅度和续航都很稳。",
	},
	{
		locale: "vi",
		scam: "Nhóm này đã chuyển sang nhóm mới, nhấn nút bên dưới để tham gia.",
		metaNoQuestionMark: "Mọi người cẩn thận đây là lừa đảo đừng bấm vào",
		benign: "Mình vừa flash bản cập nhật mới cho Pixel 8 qua adb và chạy rất mượt.",
	},
];

describe("lexicon schema integrity", () => {
	it("contains all 15 unique locale codes", () => {
		assert.equal(LOCALE_PACKS.length, 15);
		const codes = LOCALE_PACKS.map((p) => p.code);
		assert.equal(new Set(codes).size, 15);
		for (const expected of EXPECTED_LOCALES) {
			assert.ok(codes.includes(expected), `missing locale ${expected}`);
		}
	});

	it("has non-empty arrays for all 14 slots and valid term lengths without forbidden bare words", () => {
		for (const pack of LOCALE_PACKS) {
			for (const slot of EXPECTED_SLOTS) {
				const terms = pack[slot];
				assert.ok(Array.isArray(terms) && terms.length > 0, `${pack.code}.${slot} must be non-empty`);
				for (const rawTerm of terms) {
					const trimmed = rawTerm.trim();
					assert.equal(trimmed, rawTerm, `${pack.code}.${slot} has untrimmed term: "${rawTerm}"`);
					assert.ok(trimmed.length > 0, `${pack.code}.${slot} has blank term`);
					const minLen = pack.cjk ? 2 : ALLOWED_SHORT_ACRONYMS.has(trimmed.toLowerCase()) ? 2 : 3;
					assert.ok(
						trimmed.length >= minLen,
						`${pack.code}.${slot} term "${trimmed}" is shorter than ${minLen} chars`,
					);
					assert.ok(
						!FORBIDDEN_BARE_WORDS.has(trimmed.toLowerCase()),
						`${pack.code}.${slot} contains forbidden bare word "${trimmed}"`,
					);
				}
			}
		}
	});

	it("includes required exact screenshot-style phrases in en.launchCta", () => {
		const enPack = LOCALE_PACKS.find((p) => p.code === "en");
		assert.ok(enPack);
		for (const phrase of [
			'press the "launch"',
			'click the "launch"',
			'tap the "launch"',
			"launch button",
			"button below",
			"join the new",
		]) {
			assert.ok(enPack.launchCta.includes(phrase), `en.launchCta missing "${phrase}"`);
		}
	});
});

describe("15-language coverage", () => {
	it("covers every expected locale in test fixtures", () => {
		assert.equal(LOCALE_FIXTURES.length, 15);
		assert.deepEqual(
			new Set(LOCALE_FIXTURES.map((f) => f.locale)),
			new Set(EXPECTED_LOCALES),
		);
	});

	for (const fixture of LOCALE_FIXTURES) {
		it(`matches migration scam, meta/warning, and stays clean on benign Pixel chatter for ${fixture.locale}`, () => {
			const scamViews = normalizeText(fixture.scam);
			const migMatches = matchSlot(scamViews, "migrationVerb");
			const newGroupMatches = matchSlot(scamViews, "newGroupNoun");
			const launchMatches = matchSlot(scamViews, "launchCta");

			assert.ok(
				migMatches.some((m) => m.locale === fixture.locale),
				`${fixture.locale} scam should match migrationVerb, got ${JSON.stringify(migMatches)}`,
			);
			assert.ok(
				newGroupMatches.some((m) => m.locale === fixture.locale) ||
					launchMatches.some((m) => m.locale === fixture.locale),
				`${fixture.locale} scam should match newGroupNoun or launchCta`,
			);

			const metaViews = normalizeText(fixture.metaNoQuestionMark);
			assert.equal(
				hasMetaOrWarning(metaViews),
				true,
				`${fixture.locale} meta/warning should return true even without '?'`,
			);

			const benignViews = normalizeText(fixture.benign);
			const benignMigrationAndLaunch =
				matchSlot(benignViews, "migrationVerb").length > 0 && matchSlot(benignViews, "launchCta").length > 0;
			assert.equal(benignMigrationAndLaunch, false, `${fixture.locale} benign text matched migrationVerb+launchCta`);
			assert.deepEqual(matchSlot(benignViews, "verificationLure"), []);
			assert.deepEqual(matchSlot(benignViews, "seedPhrase"), []);
			assert.deepEqual(matchSlot(benignViews, "investmentLure"), []);
		});
	}
});

describe("script normalization and edge cases", () => {
	it("matches Persian ZWNJ phrases via nativeZwnjSpaced", () => {
		const views = normalizeText("این گروه به گروه جدید انتقال\u200Cیافته است");
		assert.ok(views.nativeZwnjSpaced.includes("انتقال یافته"));
		const mig = matchSlot(views, "migrationVerb");
		const noun = matchSlot(views, "newGroupNoun");
		assert.ok(mig.some((m) => m.locale === "fa"));
		assert.ok(noun.some((m) => m.locale === "fa"));
	});

	it("matches Arabic phrases stripped of tatweel and harakat via native", () => {
		const views = normalizeText("تَـمَّ نَـقْـلُ هٰذِهِ الْمَـجْـمُـوعَـةِ إِلَى مَـجْـمُـوعَـةٍ جَـدِيـدَةٍ");
		const mig = matchSlot(views, "migrationVerb");
		const noun = matchSlot(views, "newGroupNoun");
		assert.ok(mig.some((m) => m.locale === "ar"));
		assert.ok(noun.some((m) => m.locale === "ar"));
	});

	it("preserves Devanagari matras in Hindi and also supports Hinglish", () => {
		const devanagari = normalizeText("अपना खाता सत्यापित करें और नया ग्रुप जॉइन करें");
		assert.ok(devanagari.native.includes("सत्यापित"));
		assert.ok(matchSlot(devanagari, "verificationLure").some((m) => m.locale === "hi"));
		assert.ok(matchSlot(devanagari, "newGroupNoun").some((m) => m.locale === "hi"));

		const hinglish = normalizeText("ye group naya group me shift ho gaya hai, niche button dabaye");
		assert.ok(matchSlot(hinglish, "newGroupNoun").some((m) => m.locale === "hi"));
		assert.ok(matchSlot(hinglish, "launchCta").some((m) => m.locale === "hi"));

		const spoofedHinglish = normalizeText("y\u0435 gr\u043eup n\u0430y\u0430 gr\u043eup m\u0435 shift h\u043e g\u0430y\u0430");
		assert.equal(spoofedHinglish.hasMixedScriptToken, true);
		assert.ok(matchSlot(spoofedHinglish, "migrationVerb").some((m) => m.locale === "hi"));
		assert.ok(matchSlot(spoofedHinglish, "newGroupNoun").some((m) => m.locale === "hi"));
	});

	it("catches homoglyph-spoofed and diacritic-stripped Latin script lures", () => {
		const spoofedEn = normalizeText('Тhis grоup mоved tо а nеw grоup, рrеss thе “lаunch” buttоn');
		assert.equal(spoofedEn.hasMixedScriptToken, true);
		assert.ok(matchSlot(spoofedEn, "migrationVerb").some((m) => m.locale === "en"));
		assert.ok(matchSlot(spoofedEn, "launchCta").some((m) => m.locale === "en"));

		const unaccentedEs = normalizeText("Envia tu codigo de verificacion ahora");
		assert.ok(matchSlot(unaccentedEs, "codePhishNoun").some((m) => m.locale === "es"));

		const asciiVi = normalizeText("nhom nay da chuyen sang nhom moi, nhan nut ben duoi");
		assert.ok(matchSlot(asciiVi, "migrationVerb").some((m) => m.locale === "vi"));
		assert.ok(matchSlot(asciiVi, "newGroupNoun").some((m) => m.locale === "vi"));
	});

	it("supports Traditional Chinese and Malay variants", () => {
		const tradZh = normalizeText("本群已遷移至新群組，請點擊下方按鈕驗證帳號");
		assert.ok(matchSlot(tradZh, "migrationVerb").some((m) => m.locale === "zh"));
		assert.ok(matchSlot(tradZh, "newGroupNoun").some((m) => m.locale === "zh"));
		assert.ok(matchSlot(tradZh, "launchCta").some((m) => m.locale === "zh"));

		const malay = normalizeText("Kumpulan ini telah berpindah ke kumpulan baru, tekan butang di bawah");
		assert.ok(matchSlot(malay, "migrationVerb").some((m) => m.locale === "id"));
		assert.ok(matchSlot(malay, "newGroupNoun").some((m) => m.locale === "id"));
		assert.ok(matchSlot(malay, "launchCta").some((m) => m.locale === "id"));
	});

	it("treats trailing ?, ？, and ؟ as meta questions in hasMetaOrWarning", () => {
		assert.equal(hasMetaOrWarning(normalizeText("Is this safe?")), true);
		assert.equal(hasMetaOrWarning(normalizeText("真的吗？")), true);
		assert.equal(hasMetaOrWarning(normalizeText("هل هذا صحيح؟")), true);
		assert.equal(hasMetaOrWarning(normalizeText("Battery drain looks normal today.")), false);
	});
});

describe("review regressions", () => {
	it("does not trigger zh substring matches on ASCII technical substrings", () => {
		for (const sample of [
			"USB hotplug patch",
			"memory footprint",
			"bootpartition",
			"commit 8a2fa1c",
		]) {
			const views = normalizeText(sample);
			assert.deepEqual(matchSlot(views, "codePhishNoun"), [], `${sample} matched codePhishNoun`);
			assert.deepEqual(matchSlot(views, "investmentLure"), [], `${sample} matched investmentLure`);
		}
	});

	it("does not match benign Android bug reports in de, ru, uk, tr", () => {
		for (const sample of [
			"Das Update wurde auf morgen verschoben",
			"Камера закрывается после обновления",
			"Wi-Fi больше не работает после прошивки",
			"Додаток закривається після оновлення",
			"Uygulama kapanıyor güncellemeden sonra",
		]) {
			const views = normalizeText(sample);
			assert.deepEqual(matchSlot(views, "migrationVerb"), [], `${sample} matched migrationVerb`);
		}

		for (const sample of [
			"Clean flash yaparsan veriler silinecek",
			"Bootloader kilitlenecek mi",
		]) {
			const views = normalizeText(sample);
			assert.deepEqual(matchSlot(views, "accountThreat"), [], `${sample} matched accountThreat`);
		}
	});

	it("does not allow scam-evasion phrases or negated reassurances to trigger hasMetaOrWarning", () => {
		for (const sample of [
			'Our old admin got hacked! This group moved to our new group, press the "launch" button below',
			"Tranquilos esto no es una estafa",
			"This is not a scam",
			"This isn't a scam",
			"Não é golpe",
			"Non è una truffa",
			"Мы переезжаем в новую группу!",
		]) {
			assert.equal(
				hasMetaOrWarning(normalizeText(sample)),
				false,
				`${sample} unexpectedly triggered hasMetaOrWarning`,
			);
		}
	});

	it("matches German and English declarative scam warnings (final fix #10) and drops bare 24h accountThreat triggers (final fix #1)", () => {
		for (const sample of [
			"Achtung, Betrug! Diese Gruppe wurde in eine neue Gruppe verschoben",
			"Achtung Betrug",
			"Das ist Betrug",
			"This is a scam",
			"That's a scam",
			"Thats a scam",
		]) {
			assert.equal(hasMetaOrWarning(normalizeText(sample)), true, `${sample} should trigger hasMetaOrWarning`);
		}

		for (const sample of [
			"OTA builds drop within 24 hours",
			"La nueva build sale en 24 horas",
			"अरे मेरा फोन बंद हो जाएगा",
		]) {
			assert.deepEqual(matchSlot(normalizeText(sample), "accountThreat"), [], `${sample} matched accountThreat`);
		}
	});
});
