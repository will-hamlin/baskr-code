#!/usr/bin/env bash
# Builds the baskr web client from this checkout, then serves it on this computer.
set -euo pipefail
cd "$(dirname "$0")/../.."

usage() {
    cat <<'USAGE'
Usage: bash installers/client/install-web-client.sh [--server <url>] [--port <n>] [--no-open] [--dry-run]

  --server <url>  Offer to connect to this baskr server when the client opens.
  --port <n>      Local port. The default is 4173.
  --no-open       Do not open a browser.
  --dry-run       Check the requirements and print the steps without running them.
USAGE
}
fail() { echo "$*" >&2; exit 1; }

dry_run=0
open_browser=1
server_set=0
server=
serve_args=()
while [ $# -gt 0 ]; do
    case $1 in
        --server)
            [ $# -ge 2 ] || fail "$1 needs a value."
            server_set=1
            server=$2
            shift
            ;;
        --port)
            [ $# -ge 2 ] || fail "$1 needs a value."
            serve_args+=("$1" "$2")
            shift
            ;;
        --no-open) open_browser=0 ;;
        --dry-run) dry_run=1 ;;
        -h|--help) usage; exit 0 ;;
        # It may be a mistyped --server value with credentials, so do not repeat it.
        *) usage >&2; fail "Unknown option." ;;
    esac
    shift
done
[ "$open_browser" = 0 ] || serve_args+=(--open)

run() {
    local dir=$1
    shift
    echo "[$dir] $*"
    [ "$dry_run" = 1 ] || (cd "$dir" && "$@")
}

for path in frontend/user-platform/package-lock.json installers/client/serve-web-client.mjs; do
    [ -f "$path" ] || fail "Missing installer input $path."
done
command -v node >/dev/null && command -v npm >/dev/null || fail "Install Node.js 20.19 or newer from https://nodejs.org, then rerun this script."
node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 12) || (a === 20 && b >= 19) ? 0 : 1)' ||
    fail "Node.js $(node --version) is not supported. Use 20.19 or newer in the 20 series, or 22.12 or newer."

# Stop on a bad address before the slow steps. Only the bare origin that comes
# back is used and printed from here on.
if [ "$server_set" = 1 ]; then
    server=$(node installers/client/serve-web-client.mjs --validate-server "$server") || fail "Nothing was installed. Correct --server, then rerun this script."
    serve_args+=(--server "$server")
fi

run frontend/user-platform npm ci
run frontend/user-platform npm run build
# The guarded expansion keeps an empty array safe on the Bash 3.2 in macOS.
run . node installers/client/serve-web-client.mjs ${serve_args[@]+"${serve_args[@]}"}
