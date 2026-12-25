#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
umask 077
fail() { echo "$*" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || fail "Install Docker Desktop with Compose v2, then rerun bash setup.sh."
docker info >/dev/null 2>&1 || fail "Start Docker Desktop (Linux Engine: sudo systemctl start docker), wait until running, and rerun bash setup.sh."
# Sign-in is off, and older versions can expose a 127.0.0.1 port to other devices.
engine=$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)
major=${engine#v}
major=${major%%.*}
[[ $major =~ ^[0-9]+$ ]] && ((10#$major >= 28)) || fail "This setup runs without sign-in and needs Docker Engine 28.0.0 or newer (found: ${engine:-unknown}). Upgrade Docker, then rerun bash setup.sh."
file=backend/.env
[[ -f $file ]] || cp backend/.env.example "$file"
if ! grep -Eq "^[[:space:]]*ANTHROPIC_API_KEY=[\"']?[[:alnum:]_-]+" "$file"; then
    key=${ANTHROPIC_API_KEY:-}
    if [[ -z $key ]]; then
        read -rsp 'Anthropic API key: ' key
        echo
    fi
    [[ $key =~ ^[a-zA-Z0-9_-]+$ ]] || fail "Enter a nonempty Anthropic API key."
    printf '\nANTHROPIC_API_KEY=%s\n' "$key" >> "$file"
    unset key
fi
docker compose up -d --wait ollama
docker compose exec -T ollama ollama pull nomic-embed-text
docker compose up -d --build --wait
url=http://127.0.0.1:5173
curl -fsS "$url/api/health" >/dev/null || fail "Health check failed. Run docker compose logs backend frontend."
echo "Open $url"
[[ -t 1 ]] || exit 0
if command -v open >/dev/null && [[ $(uname) == Darwin ]]; then open "$url"; elif command -v xdg-open >/dev/null; then xdg-open "$url"; fi
