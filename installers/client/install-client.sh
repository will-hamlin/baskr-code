#!/usr/bin/env bash
# Builds the baskr desktop client from this checkout, then starts it.
set -euo pipefail
cd "$(dirname "$0")/../.."

usage() {
    cat <<'USAGE'
Usage: bash installers/client/install-client.sh [--build-installer] [--dry-run]

  --build-installer  Build an installer for this system instead of starting the client.
  --dry-run          Check the requirements and print the steps without running them.
USAGE
}
fail() { echo "$*" >&2; exit 1; }

build_installer=0
dry_run=0
while [ $# -gt 0 ]; do
    case $1 in
        --build-installer) build_installer=1 ;;
        --dry-run) dry_run=1 ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "Unknown option $1." ;;
    esac
    shift
done

run() {
    local dir=$1
    shift
    echo "[$dir] $*"
    [ "$dry_run" = 1 ] || (cd "$dir" && "$@")
}

case $(uname -s) in
    Darwin) dist_script=dist:mac ;;
    Linux) dist_script=dist:linux ;;
    *) fail "This script supports macOS and Linux. On Windows run installers\\client\\install-client.cmd." ;;
esac
for path in frontend/user-platform/package-lock.json client/desktop/package-lock.json client/desktop/electron-builder.yml; do
    [ -f "$path" ] || fail "Missing installer input $path."
done
command -v node >/dev/null && command -v npm >/dev/null || fail "Install Node.js 22.12 or newer from https://nodejs.org, then rerun this script."
node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 12) ? 0 : 1)' ||
    fail "Node.js $(node --version) is too old. Electron needs 22.12 or newer."

run frontend/user-platform npm ci
run frontend/user-platform npm run build
run client/desktop npm ci
run client/desktop npm run build
if [ "$build_installer" = 1 ]; then
    run client/desktop npm run "$dist_script"
    [ "$dry_run" = 1 ] || echo "The installers are in client/desktop/release."
else
    run client/desktop npx --no-install electron .
fi
