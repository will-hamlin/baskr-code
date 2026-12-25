#!/usr/bin/env bash
# Start the baskr Server installer. All arguments are passed through.
set -eu
dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
for python in python3 python python3.14 python3.13 python3.12 python3.11; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        exec "$python" "$dir/server_installer.py" "$@"
    fi
done
{
    echo "The baskr Server installer needs Python 3.11 or newer."
    echo "  macOS:          brew install python, or download it from https://www.python.org/downloads/"
    echo "  Debian, Ubuntu: sudo apt install python3"
    echo "  Fedora:         sudo dnf install python3"
    echo "Then run this script again."
} >&2
exit 1
