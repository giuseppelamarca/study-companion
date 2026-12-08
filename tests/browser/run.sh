#!/bin/sh
# Headless Chrome check of the marks feature, all in Docker: a throwaway server (the
# study-companion image running this checkout's src/, empty data, no .env), test pages
# served over HTTP, and Puppeteer driving Chrome with the unpacked extension. It never
# touches the real service or its data. Build the image first: docker compose build web
# The mind map's keywords come from a fake model (tests/browser/fake_model.py), never a real one.
set -eu
cd "$(dirname "$0")/../.."
NET=scm-browser-check
OUT=$(mktemp -d)
chmod 777 "$OUT"
cleanup() {
  docker rm -f scm-server scm-pages >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup
docker network create "$NET" >/dev/null
docker run -d --name scm-server --network "$NET" \
  -e COMPANION_ENV_FILE=/nonexistent -e COMPANION_DATA_DIR=/data -e COMPANION_HOST=0.0.0.0 \
  -e COMPANION_ACCESS_TOKEN=e2e-token -e STUDY_BACKEND=api -e PYTHONPATH=/newsrc \
  -e FAKE_MODEL_LOG=/out/fake-model.jsonl -v "$OUT":/out \
  -v "$PWD/src":/newsrc:ro -v "$PWD/tests/browser":/check:ro --tmpfs /data:mode=1777 \
  --entrypoint python study-companion:latest /check/fake_model.py serve >/dev/null
# Two names for the page server: scm-other is another site, for a frame of another origin.
docker run -d --name scm-pages --network "$NET" --network-alias scm-other -v "$PWD/tests/browser/pages":/pages:ro \
  --entrypoint python study-companion:latest -m http.server 8000 --directory /pages >/dev/null
for _ in $(seq 30); do
  docker exec scm-server python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/login')" \
    >/dev/null 2>&1 && break
  sleep 0.5
done
docker exec scm-server python /check/seed.py >/dev/null
docker run --rm --network "$NET" -v "$PWD/extension":/ext:ro \
  -v "$PWD/tests/browser":/home/pptruser/check:ro -v "$OUT":/home/pptruser/out \
  ghcr.io/puppeteer/puppeteer:latest node /home/pptruser/check/run.mjs
echo "Screenshots: $OUT"
