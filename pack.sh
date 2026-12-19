#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
VERSION="$(python3 -c 'import json;print(json.load(open("mcdreforged.plugin.json"))["version"])')"
OUT="Palladium-${VERSION}.mcdr"
rm -f Palladium.mcdr Palladium-*.mcdr
zip -r "$OUT" palladium mcdreforged.plugin.json requirements.txt README.md README.en.md LICENSE \
    -x '*__pycache__*' -x '*.pyc'
echo "Built $OUT"
