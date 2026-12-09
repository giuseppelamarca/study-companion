#!/bin/sh
# Headless Chrome check of the stories' recorded voice on the words page (sound.js, words.js,
# grammar.js). No server and no network: voice.mjs answers every request itself, from the
# checkout's static folder and a stub of /api/voice (see the top of voice.mjs). Run it alone:
# the mini PC has 4 cores.
set -eu
cd "$(dirname "$0")/../.."
OUT=${OUT:-$(mktemp -d)}
mkdir -p "$OUT"
chmod 777 "$OUT"
docker run --rm --network none --name scv-check \
  -v "$PWD/tests/web":/home/pptruser/check:ro -v "$PWD/src/companion/static":/home/pptruser/static:ro \
  -v "$PWD/src/companion/web.py":/home/pptruser/web.py:ro -v "$OUT":/home/pptruser/out \
  ghcr.io/puppeteer/puppeteer:latest node /home/pptruser/check/voice.mjs
echo "Screenshots: $OUT"
