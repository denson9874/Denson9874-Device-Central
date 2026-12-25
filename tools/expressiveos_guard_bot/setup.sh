#!/usr/bin/env bash
# Sets up the ExpressiveOS guard bot. Run it from this folder in Terminal on the Mac:
#
#   ./setup.sh
#
# It asks for the bot token from @BotFather (typed in, not shown, kept only in the Worker's
# secrets), verifies the bot has Delete messages + Ban users rights in Expressive Group Chat,
# deploys the Worker, checks GET /health, and points Telegram's webhook at it.
# Safe to run again: it generates a fresh webhook secret and updates the hook.
# Optional: pass LOG_CHAT_ID=-100... ./setup.sh to verify the bot can post in your mod-log channel.
set -euo pipefail
cd "$(dirname "$0")"

CHAT_ID="-1004427242312"           # Expressive Group Chat (CHAT_ID in cloudflare.config.ts)
BUCKET="expressiveos-guard-bot"    # STATE
URL="${BOT_URL:-https://expressiveos-guard-bot.daryldenson-apps.workers.dev}"
LOG_CHAT_ID="${LOG_CHAT_ID:-}"

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() {
	printf '\n\033[31m%s\033[0m\n' "$*" >&2
	exit 1
}
# Reads JSON on stdin and prints one value: jget 'd.result.username'
jget() { node -e 'let s="";process.stdin.on("data",c=>s+=c).on("end",()=>{let v;try{v=new Function("d","return "+process.argv[1])(JSON.parse(s))}catch{};console.log(v??"")})' "$1"; }
# -4: the Mac's IPv6 route to Telegram can hang; pass the bot token via stdin config so it stays off argv
tg() { printf 'url = "https://api.telegram.org/bot%s/%s"\n' "$TG_TOKEN" "$1" | curl -4 -sS --max-time 30 --config - "${@:2}"; }

command -v node >/dev/null || fail "Node.js is needed (brew install node)."
command -v openssl >/dev/null || fail "openssl is needed."
command -v curl >/dev/null || fail "curl is needed."

read -rsp "Telegram bot token (from @BotFather): " TG_TOKEN
echo
[[ $TG_TOKEN =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || fail "That doesn't look like a bot token (numbers:letters)."

bold "Checking the bot"
me=$(tg getMe)
[[ $(jget 'd.ok' <<<"$me") == true ]] || fail "Telegram didn't accept the bot token: $(jget 'd.description' <<<"$me")"
BOT_ID=$(jget 'd.result.id' <<<"$me")
BOT_NAME=$(jget 'd.result.username' <<<"$me")

member=$(tg getChatMember -d chat_id="$CHAT_ID" -d user_id="$BOT_ID")
status=$(jget 'd.result && d.result.status' <<<"$member")
[[ $status == administrator || $status == creator ]] || fail "@$BOT_NAME isn't an admin of Expressive Group Chat yet (Telegram says: ${status:-$(jget 'd.description' <<<"$member")}).
Add it to the group, make it an admin with 'Delete messages' and 'Ban users' enabled, then run this again."

can_restrict=$(jget 'd.result && d.result.can_restrict_members' <<<"$member")
can_delete=$(jget 'd.result && d.result.can_delete_messages' <<<"$member")
if [[ $status != creator ]]; then
	[[ $can_restrict == true ]] || fail "@$BOT_NAME is an admin of Expressive Group Chat, but 'Ban users' (can_restrict_members) is off.
Turn on 'Ban users' in Group Info > Administrators, then run this again."
	[[ $can_delete == true ]] || fail "@$BOT_NAME is an admin of Expressive Group Chat, but 'Delete messages' (can_delete_messages) is off.
Turn on 'Delete messages' in Group Info > Administrators, then run this again."
fi
echo "@$BOT_NAME is an admin of Expressive Group Chat with can_restrict_members=true and can_delete_messages=true."

if [[ -n $LOG_CHAT_ID ]]; then
	[[ $LOG_CHAT_ID =~ ^-?[0-9]+$ ]] || fail "LOG_CHAT_ID must be a numeric chat or channel ID (e.g. -1001234567890)."
	bold "Checking LOG_CHAT_ID ($LOG_CHAT_ID)"
	log_chat=$(tg getChat -d chat_id="$LOG_CHAT_ID")
	[[ $(jget 'd.ok' <<<"$log_chat") == true ]] || fail "Telegram couldn't read LOG_CHAT_ID $LOG_CHAT_ID: $(jget 'd.description' <<<"$log_chat")"
	log_type=$(jget 'd.result && d.result.type' <<<"$log_chat")
	log_member=$(tg getChatMember -d chat_id="$LOG_CHAT_ID" -d user_id="$BOT_ID")
	log_status=$(jget 'd.result && d.result.status' <<<"$log_member")
	[[ $log_status == administrator || $log_status == creator ]] || fail "@$BOT_NAME isn't an admin of LOG_CHAT_ID $LOG_CHAT_ID (status: ${log_status:-$(jget 'd.description' <<<"$log_member")})."
	if [[ $log_type == channel && $log_status != creator ]]; then
		can_post=$(jget 'd.result && d.result.can_post_messages' <<<"$log_member")
		[[ $can_post == true ]] || fail "@$BOT_NAME is an admin in channel $LOG_CHAT_ID, but 'Post messages' (can_post_messages) is off."
	fi
	echo "@$BOT_NAME can post in LOG_CHAT_ID $LOG_CHAT_ID ($log_type)."
	echo "Make sure LOG_CHAT_ID in cloudflare.config.ts is set to \"$LOG_CHAT_ID\" before deploying if you want live log cards."
else
	echo "Note: LOG_CHAT_ID env var not passed. To enable mod-log cards with Unban/Allow buttons,"
	echo "add @$BOT_NAME as admin to your private Expressive Mod Log channel, set LOG_CHAT_ID in"
	echo "cloudflare.config.ts, and redeploy (or run LOG_CHAT_ID=-100... ./setup.sh to verify access)."
fi

TG_SECRET=$(openssl rand -hex 32)

bold "Deploying the Worker"
npm ci --no-audit --no-fund
npx cf auth whoami >/dev/null 2>&1 || npx cf auth login
# </dev/null: a prompt fails instead of waiting unseen. On a second run the bucket is already there.
if npx cf r2 buckets create --name "$BUCKET" </dev/null >/dev/null 2>&1; then
	echo "Made the R2 bucket $BUCKET."
else
	echo "R2 bucket $BUCKET: already there, or cf deploy makes it."
fi
umask 077
secrets=$(mktemp)
trap 'rm -f "$secrets"' EXIT INT TERM
printf '{"TELEGRAM_BOT_TOKEN":"%s","TELEGRAM_WEBHOOK_SECRET":"%s"}\n' \
	"$TG_TOKEN" "$TG_SECRET" >"$secrets"
npx cf deploy --secrets-file "$secrets" --message "setup.sh"
rm -f "$secrets"

health=""
for _ in 1 2 3 4 5 6; do
	if health=$(curl -fsS --max-time 10 "$URL/health" 2>/dev/null) && [[ $(jget 'd.ok' <<<"$health") == true ]]; then
		break
	fi
	sleep 5
done
[[ $(jget 'd.ok' <<<"$health") == true ]] || fail "The Worker doesn't report healthy at $URL/health yet. If cf deploy printed another address, run again with BOT_URL=<that address> ./setup.sh"
echo "Health check OK: mode=$(jget 'd.mode' <<<"$health"), cas_mode=$(jget 'd.cas_mode' <<<"$health"), log_chat_configured=$(jget 'd.log_chat_configured' <<<"$health")."

bold "Pointing Telegram at the Worker"
hook=$(tg setWebhook -d url="$URL/telegram" -d secret_token="$TG_SECRET" -d max_connections=1 \
	--data-urlencode 'allowed_updates=["message","edited_message","chat_member","callback_query"]')
[[ $(jget 'd.ok' <<<"$hook") == true ]] || fail "setWebhook failed: $(jget 'd.description' <<<"$hook")"
echo "Telegram sends updates to $URL/telegram."

bold "All set"
echo "DM @$BOT_NAME with /guardstatus to check live rights and mode, or /guardtest <sample text> to test scoring."
echo "Use /guardmode dry in DM anytime to switch to log-only mode without redeploying."
