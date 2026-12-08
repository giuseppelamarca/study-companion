#!/bin/sh
# Headless Chrome check of the study page for the iPad (/study), all in Docker: a
# throwaway server (the study-companion image running this checkout's src/ and
# extension/, empty data, no .env) and Puppeteer driving Chrome as an iPad, with touch
# and a pen. The page is opened by a host name, not localhost, so it is not a secure
# context, as on the iPad. It never touches the real service or its data, and uses its
# own names (scw-*), but run it alone: the mini PC has 4 cores.
# The mind map's keywords come from a fake model (tests/browser/fake_model.py), never a real one.
set -eu
cd "$(dirname "$0")/../.."
NET=scw-check
IMAGE=${IMAGE:-study-companion:latest}
OUT=${OUT:-$(mktemp -d)}
mkdir -p "$OUT"
chmod 777 "$OUT"
cleanup() {
  docker rm -f scw-server >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker network create "$NET" >/dev/null
docker run -d --name scw-server --network "$NET" \
  -e COMPANION_ENV_FILE=/nonexistent -e COMPANION_DATA_DIR=/data -e COMPANION_HOST=0.0.0.0 \
  -e COMPANION_ACCESS_TOKEN=e2e-token -e STUDY_BACKEND=api -e PYTHONPATH=/newsrc \
  -e FAKE_MODEL_LOG=/out/fake-model.jsonl -v "$OUT":/out \
  -e COMPANION_EXTENSION_DIR=/ext \
  -v "$PWD/src":/newsrc:ro -v "$PWD/extension":/ext:ro \
  -v "$PWD/tests/web":/check:ro -v "$PWD/tests/browser/pages":/check-pages:ro \
  -v "$PWD/tests/browser/fake_model.py":/fake/fake_model.py:ro \
  --tmpfs /data:mode=1777 --entrypoint python "$IMAGE" /fake/fake_model.py serve >/dev/null
for _ in $(seq 30); do
  docker exec scw-server python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/login')" \
    >/dev/null 2>&1 && break
  sleep 0.5
done
docker exec scw-server python /check/seed.py >/dev/null
docker run --rm --network "$NET" \
  -v "$PWD/tests/web":/home/pptruser/check:ro -v "$PWD/tests/browser/pages":/home/pptruser/pages:ro \
  -v "$OUT":/home/pptruser/out \
  ghcr.io/puppeteer/puppeteer:latest node /home/pptruser/check/run.mjs
echo "Screenshots: $OUT"
