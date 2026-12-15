#!/usr/bin/env bash
# Run GalManager straight from the source checkout.
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
exec python3 -m galmanager "$@"
