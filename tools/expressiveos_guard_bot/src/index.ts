import type { BotEnv } from "./env.ts";

export default {
	async fetch(_request: Request, _env: BotEnv): Promise<Response> {
		return new Response("ExpressiveOS guard bot\n");
	},
};
