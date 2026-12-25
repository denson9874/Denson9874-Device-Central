// A phone's releases: the flasher.json manifest flasher_publish.py writes to R2, served by the
// Worker at /api/releases/<device>. Checked here the way the publish script checks it.

export interface ReleaseFile {
	file: string;
	size: number;
	sha256: string;
}

export interface Release {
	name: string;
	channel: "release" | "testers";
	android: string;
	version: string;
	type: string;
	/** Build date, YYYY-MM-DD. */
	date: string;
	published: string;
	zip: ReleaseFile;
	/** The stock boot of a BakaSU build (its zip's boot has Wild Kernels' kernel), for installing it without root. */
	bootStock: ReleaseFile | null;
	root: "bakasu" | null;
	/** android-info.txt's lines. */
	requirements: string[];
	/**
	 * The stock firmware the build was made on. Optional, and flasher_publish.py doesn't write it
	 * yet; when present, the page warns if the phone's bootloader differs.
	 */
	firmware?: { bootloader?: string; baseband?: string };
	/** Set when served from the 1.x fallback manifest (/api/releases/<device>) while no v2 manifest exists yet. */
	legacyV1?: boolean;
}

/** Where users get the BakaSU app (expressiveos-cheetah/ksu/ksu.conf's manager_release_url and manager_nightly_url). */
export const BAKASU_RELEASE_URL = "https://github.com/Baka-SU/BakaSU/releases";
export const BAKASU_NIGHTLY_URL = "https://github.com/Baka-SU/BakaSU/actions";

export class ReleasesError extends Error {
	constructor(
		message: string,
		readonly kind: "none" | "network" | "invalid",
	) {
		super(message);
		this.name = "ReleasesError";
	}
}

const SHA256_RE = /^[0-9a-f]{64}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const TIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

const nameRe = (device: string, vanilla: boolean) =>
	new RegExp(`^ExpressiveOS-\\d+\\.\\d+-\\d{8}-${device}-[0-9][0-9.]*-${vanilla ? "Vanilla-" : ""}[A-Za-z]+(?:-r\\d+)?$`);

/**
 * A Vanilla build (no Google apps), by its name: -Vanilla follows the version. The two editions are
 * signed with different keys, so going from one to the other takes a clean install.
 */
export const isVanilla = (r: Pick<Release, "name">) => /^ExpressiveOS-[^-]+-[^-]+-[^-]+-[^-]+-Vanilla-/.test(r.name);

/** What the page calls a build: its version, and Vanilla for one. */
export const releaseTitle = (r: Pick<Release, "name" | "version">) => `ExpressiveOS ${r.version}${isVanilla(r) ? " Vanilla" : ""}`;

function fileOk(f: unknown, want: string): f is ReleaseFile {
	if (!f || typeof f !== "object") return false;
	const r = f as Record<string, unknown>;
	return r.file === want && Number.isSafeInteger(r.size) && (r.size as number) > 0 && typeof r.sha256 === "string" && SHA256_RE.test(r.sha256);
}

/** Why an entry isn't a usable release of the device, or null. */
export function releaseError(e: unknown, device: string, vanilla = false): string | null {
	if (!e || typeof e !== "object") return "not an object";
	const r = e as Record<string, unknown>;
	if (typeof r.name !== "string" || !nameRe(device, vanilla).test(r.name)) return `name ${String(r.name).slice(0, 80)}`;
	if (r.channel !== "release" && r.channel !== "testers") return `${r.name}: channel`;
	for (const k of ["android", "version", "type"]) if (typeof r[k] !== "string") return `${r.name}: ${k}`;
	if (typeof r.date !== "string" || !DATE_RE.test(r.date)) return `${r.name}: date`;
	if (typeof r.published !== "string" || !TIME_RE.test(r.published)) return `${r.name}: published`;
	if (!fileOk(r.zip, `${r.name}-fastboot.zip`)) return `${r.name}: zip`;
	// Entries written before BakaSU have no bootStock: they're builds without root
	if (r.bootStock === undefined) r.bootStock = null;
	if (r.bootStock !== null && !fileOk(r.bootStock, `${r.name}-boot-stock.img`)) return `${r.name}: bootStock`;
	if (r.root !== (r.bootStock === null ? null : "bakasu")) return `${r.name}: root`;
	if (!Array.isArray(r.requirements) || !r.requirements.every((x) => typeof x === "string")) return `${r.name}: requirements`;
	if (r.firmware !== undefined) {
		const f = r.firmware as Record<string, unknown> | null;
		if (!f || typeof f !== "object") return `${r.name}: firmware`;
		for (const k of ["bootloader", "baseband"]) if (f[k] !== undefined && typeof f[k] !== "string") return `${r.name}: firmware.${k}`;
	}
	return null;
}

/** A release name's -rN (a second release of the day is -r2...), 1 without one. */
export function rnum(name: string): number {
	const m = /-r(\d+)$/.exec(name);
	return m ? Number(m[1]) : 1;
}

/**
 * The manifest's usable releases, newest first. Entries that don't check out are left out, but a
 * manifest listing one (name, channel) twice isn't valid: the page tells builds apart by the two.
 */
export function parseManifest(value: unknown, device: string, vanilla = false): { releases: Release[]; skipped: string[] } {
	if (!value || typeof value !== "object") throw new ReleasesError("The build list isn't valid", "invalid");
	const m = value as Record<string, unknown>;
	if (m.schema !== 1) throw new ReleasesError("The build list is in a newer format than this page knows; reload the page", "invalid");
	if (m.device !== device) throw new ReleasesError(`The build list is for ${String(m.device)}, not ${device}`, "invalid");
	if (!Array.isArray(m.releases)) throw new ReleasesError("The build list isn't valid", "invalid");
	const releases: Release[] = [];
	const skipped: string[] = [];
	const seen = new Set<string>();
	for (const e of m.releases) {
		// Counted whether or not the entry checks out: the same name can be in both channels, once each
		if (e && typeof e === "object" && typeof e.name === "string" && typeof e.channel === "string") {
			const key = JSON.stringify([e.name, e.channel]);
			if (seen.has(key)) throw new ReleasesError("The build list isn't valid", "invalid");
			seen.add(key);
		}
		const why = releaseError(e, device, vanilla);
		if (why) skipped.push(why);
		else releases.push(e as Release);
	}
	// Newest first, as flasher_publish.py orders them: date, then publish time, then -rN. A -rN counts
	// only the zips of one name on one day, so a same-day 1.1 after 1.0-r3 has none of its own.
	releases.sort((a, b) => b.date.localeCompare(a.date) || b.published.localeCompare(a.published) || rnum(b.name) - rnum(a.name));
	return { releases, skipped };
}

async function requestManifest(url: string, signal?: AbortSignal): Promise<Response> {
	try {
		return await fetch(url, { signal, headers: { Accept: "application/json" } });
	} catch (e) {
		if (signal?.aborted) throw e;
		throw new ReleasesError("Couldn't reach the build list. Check your connection and try again.", "network");
	}
}

async function parseResponseManifest(res: Response, device: string): Promise<{ releases: Release[]; skipped: string[] }> {
	let value: unknown;
	try {
		value = await res.json();
	} catch {
		throw new ReleasesError("The build list isn't valid", "invalid");
	}
	return parseManifest(value, device);
}

export async function fetchReleases(device: string, signal?: AbortSignal): Promise<Release[]> {
	const enc = encodeURIComponent(device);
	const res = await requestManifest(`/api/releases/v2/${enc}`, signal);
	if (res.status === 404) {
		// Until a phone's first EOS 2.0 release is published to expressiveos/v2/<device>/flasher.json,
		// fall back to its live 1.x manifest so pre-launch Worker deploys and staggered rollouts stay live.
		const v1Res = await requestManifest(`/api/releases/${enc}`, signal);
		if (v1Res.status === 404) throw new ReleasesError("There are no ExpressiveOS builds for this phone yet.", "none");
		if (!v1Res.ok) throw new ReleasesError(`The build list didn't load (HTTP ${v1Res.status}). Try again in a minute.`, "network");
		const { releases, skipped } = await parseResponseManifest(v1Res, device);
		for (const r of releases) r.legacyV1 = true;
		if (skipped.length) console.warn("Builds left out of the list:", skipped);
		return releases;
	}
	if (!res.ok) throw new ReleasesError(`The build list didn't load (HTTP ${res.status}). Try again in a minute.`, "network");
	const { releases, skipped } = await parseResponseManifest(res, device);
	if (skipped.length) console.warn("Builds left out of the list:", skipped);
	if (!releases.some((r) => r.channel === "release")) {
		// If v2 only has testers builds (or an empty list) so far, keep the live 1.x Official release
		// available for regular visitors while still letting ?testers see the v2 testers build.
		try {
			const v1Res = await requestManifest(`/api/releases/${enc}`, signal);
			if (v1Res.ok) {
				const { releases: v1Releases } = await parseResponseManifest(v1Res, device);
				for (const r of v1Releases) {
					if (r.channel === "release") {
						r.legacyV1 = true;
						releases.push(r);
					}
				}
				releases.sort((a, b) => b.date.localeCompare(a.date) || b.published.localeCompare(a.published) || rnum(b.name) - rnum(a.name));
			}
		} catch (e) {
			if (signal?.aborted) throw e;
		}
	}
	return releases;
}

/**
 * The phone's Vanilla builds. They come from the Vanilla maintainer's own server, through the
 * Worker, with a manifest of the same format. Only Vanilla releases count in it. When it can't be
 * read the page still has the builds with Google apps, so that is never an error.
 */
export async function fetchVanillaReleases(device: string, signal?: AbortSignal): Promise<Release[]> {
	try {
		const res = await requestManifest(`/api/releases/vanilla/${encodeURIComponent(device)}`, signal);
		if (!res.ok) return [];
		const { releases, skipped } = parseManifest(await res.json(), device, true);
		if (skipped.length) console.warn("Vanilla builds left out of the list:", skipped);
		// Testers builds stay in the list: the page only shows them when opened with ?testers.
		return releases;
	} catch (e) {
		if (signal?.aborted) throw e;
		console.warn("The Vanilla build list didn't load:", e);
		return [];
	}
}

/** Where the Worker serves a release's file: v2 unless loaded from the 1.x fallback manifest; testers in testers/; Vanilla builds from vanilla/. */
export const fileUrl = (device: string, release: Pick<Release, "channel" | "legacyV1">, file: string) =>
	isVanilla({ name: file })
		? `/dl/vanilla/${encodeURIComponent(device)}/${encodeURIComponent(file)}`
		: `/dl/${release.legacyV1 ? "" : "v2/"}${encodeURIComponent(device)}/${release.channel === "testers" ? "testers/" : ""}${encodeURIComponent(file)}`;

export function formatBytes(n: number): string {
	if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(n >= 10 * 1024 ** 3 ? 0 : 1)} GB`;
	if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`;
	if (n >= 1024) return `${Math.round(n / 1024)} KB`;
	return `${n} bytes`;
}
