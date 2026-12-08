#!/bin/sh
# WebKit check of the study page for the iPad: the same throwaway server as run.sh, seeded
# the same way, and Playwright's WebKit (the engine of Safari) as an "iPad Pro 11", with
# touch. It is the nearest thing to Safari on this machine, not Safari itself. The page is
# opened by a host name, not localhost, so it is not a secure context, as on the iPad.
# It never touches the real service or its data, and uses its own names (scr-*), but run
# it alone: the mini PC has 4 cores. Needs the network once, for npm to fetch Playwright.
# The mind map's keywords come from a fake model (tests/browser/fake_model.py), never a real one.
set -eu
cd "$(dirname "$0")/../.."
NET=scr-check
IMAGE=${IMAGE:-study-companion:latest}
PLAYWRIGHT=1.49.1 # the npm version must match the image's browsers
OUT=${OUT:-$(mktemp -d)}
mkdir -p "$OUT"
chmod 777 "$OUT"
cleanup() {
  docker rm -f scr-server >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker network create "$NET" >/dev/null
docker run -d --name scr-server --network "$NET" \
  -e COMPANION_ENV_FILE=/nonexistent -e COMPANION_DATA_DIR=/data -e COMPANION_HOST=0.0.0.0 \
  -e COMPANION_ACCESS_TOKEN=e2e-token -e STUDY_BACKEND=api -e PYTHONPATH=/newsrc \
  -e FAKE_MODEL_LOG=/out/fake-model.jsonl -v "$OUT":/out \
  -e COMPANION_EXTENSION_DIR=/ext \
  -v "$PWD/src":/newsrc:ro -v "$PWD/extension":/ext:ro \
  -v "$PWD/tests/web":/check:ro -v "$PWD/tests/browser/pages":/check-pages:ro \
  -v "$PWD/tests/browser/fake_model.py":/fake/fake_model.py:ro \
  --tmpfs /data:mode=1777 --entrypoint python "$IMAGE" /fake/fake_model.py serve >/dev/null
for _ in $(seq 30); do
  docker exec scr-server python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/login')" \
    >/dev/null 2>&1 && break
  sleep 0.5
done
docker exec scr-server python /check/seed.py >/dev/null
docker run --rm --network "$NET" --ipc=host \
  -e SERVER=http://scr-server:8765 \
  -v "$PWD/tests/web":/check:ro -v "$PWD/tests/browser/pages":/pages:ro -v "$OUT":/out \
  "mcr.microsoft.com/playwright:v$PLAYWRIGHT-noble" \
  sh -c "mkdir -p /tmp/pw && cd /tmp/pw && npm init -y >/dev/null && npm i -s playwright@$PLAYWRIGHT >/dev/null && cp /check/webkit.mjs . && node webkit.mjs"
echo "Screenshots: $OUT"
