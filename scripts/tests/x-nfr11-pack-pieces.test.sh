#!/usr/bin/env bash
# The system disk in pieces as it is published (subsystems/dsa/guest/image/pack-pieces.py).
set -euo pipefail
cd "$(dirname "$0")/../.."
uv run scripts/tests/pack_pieces_test.py
