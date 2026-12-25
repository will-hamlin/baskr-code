#!/usr/bin/env bash
# Installs a real server with install-server.sh, checks it from the outside,
# installs again on top of it, and removes it.
#
#     bash installers/server/tests/smoke.sh
#
# Needs Docker, curl, jq, and Python 3.11 or newer. It ERASES the database it
# creates, so it refuses to start if this checkout or this computer already has
# a baskr server. No request goes to a paid provider: the Anthropic key is fake
# and monitoring sources are off. Embeddings come from the bundled Ollama.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."

port=${SMOKE_PORT:-18080}
base=http://127.0.0.1:$port
origin=https://client.example.org
fake_key=fake-smoke-key-never-valid
work=$(mktemp -d)

step() { echo; echo "== $*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }
compose() { docker compose -p "$project" -f compose.server.yml --env-file .env.server --profile ollama "$@"; }

# The installer ignores these variables. Without them, so do the commands here,
# and "down --volumes" can only reach the project that the installer creates.
project=baskr-server
unset COMPOSE_PROJECT_NAME COMPOSE_FILE COMPOSE_PROFILES COMPOSE_ENV_FILES \
    SERVER_BIND_HOST SERVER_PORT POSTGRES_PASSWORD BASKR_SERVER_ENV BASKR_CADDYFILE

# Compose finds containers by label and volumes by name, so look for both. A
# question that Docker does not answer must stop the test, not pass as "none".
label="label=com.docker.compose.project=$project"
labelled=$(docker ps -aq --filter "$label" && docker volume ls -q --filter "$label" &&
    docker network ls -q --filter "$label") || { rmdir "$work"; fail "Docker did not answer."; }
names=$(docker ps -a --format '{{.Names}}' && docker volume ls --format '{{.Name}}' &&
    docker network ls --format '{{.Name}}') || { rmdir "$work"; fail "Docker did not answer."; }
existing=$labelled
while IFS= read -r name; do
    case $name in "$project"[-_]*) existing+=$name ;; esac
done <<<"$names"
if [ -e .env.server ] || [ -n "$existing" ]; then
    rmdir "$work"
    fail "A baskr server is already installed here. This test would erase it."
fi

cleanup() {
    status=$?
    trap - EXIT
    if [ "$status" != 0 ]; then
        compose ps -a || true
        compose logs --no-color --tail 200 || true
    fi
    compose down --volumes --remove-orphans || true
    rm -rf "$work" .env.server
    exit "$status"
}
trap cleanup EXIT

# expect <wanted> <actual> <what>
expect() { [ "$1" = "$2" ] || fail "$3: expected '$1', got '$2'"; echo "ok  $3"; }

# code <token or ""> <path> [curl options]: only the HTTP status
code() {
    local token=$1 path=$2
    shift 2
    curl -sS --max-time 60 -o /dev/null -w '%{http_code}' ${token:+-H "Authorization: Bearer $token"} "$@" "$base$path"
}

# api <token or ""> <path> [curl options]: the body of a successful answer
api() {
    local token=$1 path=$2
    shift 2
    curl -fsS --max-time 60 ${token:+-H "Authorization: Bearer $token"} "$@" "$base$path"
}

json=(-H 'Content-Type: application/json')

# Runs the installer and sets operator, invite, and link. Its output holds
# secrets, so only a redacted copy is shown.
install_server() {
    if ! ANTHROPIC_API_KEY=$fake_key bash installers/server/install-server.sh --non-interactive \
        --server-name "Smoke Test Server" --server-port "$port" --public-server-url "$base" \
        --cors-allowed-origins "$origin" >"$work/install.log" 2>&1; then
        cat "$work/install.log"
        fail "the installer stopped"
    fi
    operator=$(sed -n 's/^  Operator token   //p' "$work/install.log")
    invite=$(sed -n 's/^  Invite code      //p' "$work/install.log")
    link=$(sed -n 's/^  Connection link  //p' "$work/install.log")
    [ -n "$operator" ] && [ -n "$invite" ] && [ -n "$link" ] || fail "the installer printed no credentials"
    if [ "${GITHUB_ACTIONS:-}" = true ]; then
        echo "::add-mask::$operator"
        echo "::add-mask::$invite"
    fi
    sed -e "s|$operator|[operator token]|g" -e "s|$invite|[invite code]|g" "$work/install.log"
    if grep -q "$fake_key" "$work/install.log"; then fail "the installer printed an API key"; fi
}

# Removing or replacing a container drops its log, so save it before that.
save_logs() {
    compose logs --no-color server >"$work/server.log" || fail "the server's log could not be read"
    [ -s "$work/server.log" ] || fail "the server's log is empty"
    compose logs --no-color postgres redis ollama >"$work/others.log" || fail "the other logs could not be read"
    cat "$work/server.log" "$work/others.log" >>"$work/services.log"
}

check_health() {
    api "" /api/health | jq -e '.status == "ok" and .postgres == "up" and .redis == "up" and .scheduler == "running"' >/dev/null ||
        fail "the server is not healthy"
    echo "ok  the server, its database, Redis, and the scheduler are up"
}

# The operator's own lines are kept by the installer. These stop the scheduler
# from contacting literature sources during the test.
printf '%s\n' 'SOURCES_ENABLED=' 'BACKFILL_ENABLED=false' 'AUTO_QUESTIONS_ENABLED=false' >.env.server

step "Install"
install_server
check_health
expect 600 "$(stat -c %a .env.server)" "only the owner can read .env.server"
expect "baskr://connect?server=http%3A%2F%2F127.0.0.1%3A$port&invite=$invite" "$link" "the connection link names this server and invite"

step "Exposure"
published=$(compose ps -aq | xargs docker inspect |
    jq -c '[.[].HostConfig.PortBindings // {} | to_entries[] | .key as $port | .value[] | [$port, .HostIp, .HostPort]]')
expect "[[\"8000/tcp\",\"127.0.0.1\",\"$port\"]]" "$published" "only the server is published, on the configured address"
address=$(hostname -I | awk '{print $1}')
if [ -n "$address" ] && curl -s --max-time 5 -o /dev/null "http://$address:$port/api/health"; then
    fail "the server answers on $address, which was not configured"
fi
echo "ok  the server does not answer on another address of this computer"

step "Authentication"
for path in /api/auth/session /api/papers/flagged /api/context /api/operator/invites /api/settings /api/dev/status; do
    expect 401 "$(code "" "$path")" "$path without a token"
    expect 401 "$(code wrong-token "$path")" "$path with a wrong token"
done
info=$(api "" /api/server/info)
jq -e '.server_name == "Smoke Test Server"' <<<"$info" >/dev/null || fail "/api/server/info does not name the server"
if grep -qF -e "$fake_key" -e "$operator" -e "$invite" <<<"$info"; then fail "/api/server/info reveals a secret"; fi
expect true "$(api "$operator" /api/auth/session | jq .tenant.is_operator)" "the operator token opens an operator workspace"

step "Browser clients"
# The status and the allowed origin that a browser's preflight request gets.
preflight() {
    curl -sS --max-time 60 -o /dev/null -w '%{http_code} %header{access-control-allow-origin}' -X OPTIONS \
        -H "Origin: $1" -H 'Access-Control-Request-Method: GET' \
        -H 'Access-Control-Request-Headers: authorization' "$base/api/auth/session"
}
expect "200 $origin" "$(preflight "$origin")" "the configured web client is allowed"
expect "400 " "$(preflight https://other.example.org)" "another origin is refused"

step "Invite"
redeem() { jq -n --arg code "$1" --arg name "$2" '{code: $code, workspace_name: $name}'; }
member=$(redeem "$invite" "Smoke lab" | api "" /api/invites/redeem "${json[@]}" --data-binary @- | jq -er .token)
[ "${GITHUB_ACTIONS:-}" != true ] || echo "::add-mask::$member"
expect 400 "$(redeem "$invite" "Second lab" | code "" /api/invites/redeem "${json[@]}" --data-binary @-)" "the invite works only once"
expect false "$(api "$member" /api/auth/session | jq .tenant.is_operator)" "the invited workspace is not an operator"
expect 403 "$(code "$member" /api/operator/invites)" "the invited workspace cannot manage invites"

step "Data"
api "$member" /api/workspace/disclosure -X POST >/dev/null
# The server embeds this text with the model that the installer downloaded.
item=$(api "$member" /api/context/text "${json[@]}" --data-binary '{"text":"Installer smoke test","type":"question"}' | jq -er .id)
has_item() { api "$1" /api/context | jq --arg id "$item" 'any(.items[]; .id == $id and .text == "Installer smoke test")'; }
expect true "$(has_item "$member")" "the workspace has its context"
expect false "$(has_item "$operator")" "another workspace does not see it"

step "Stop and start"
save_logs
compose down
if curl -s --max-time 5 -o /dev/null "$base/api/health"; then fail "the server still answers after down"; fi
compose up -d --wait
check_health
expect true "$(has_item "$member")" "the data and the member's token survived"

step "Install again"
password=$(sed -n 's/^POSTGRES_PASSWORD=//p' .env.server)
[ -n "$password" ] || fail ".env.server has no database password"
old_operator=$operator
old_invite=$invite
save_logs
install_server
check_health
[ "$password" = "$(sed -n 's/^POSTGRES_PASSWORD=//p' .env.server)" ] || fail "the database password changed"
for line in 'SOURCES_ENABLED=' 'BACKFILL_ENABLED=false' 'AUTO_QUESTIONS_ENABLED=false'; do
    expect 1 "$(grep -cxF "$line" .env.server)" "the operator's line $line was kept once"
done
[ "$old_operator" != "$operator" ] || fail "the operator token was not replaced"
expect 401 "$(code "$old_operator" /api/auth/session)" "the old operator token stopped working"
expect true "$(api "$operator" /api/auth/session | jq .tenant.is_operator)" "the new operator token works"
expect true "$(has_item "$member")" "the database was kept"

step "Logs"
save_logs
for secret in "$operator" "$old_operator" "$invite" "$old_invite" "$member" "$password" "$fake_key"; do
    if grep -qF -- "$secret" "$work/services.log"; then fail "a service log contains a secret"; fi
done
echo "ok  no service log contains a secret"

echo
echo "The server installer smoke test passed."
