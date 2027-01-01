#!/usr/bin/env bash
# Start (or stop) one mock HoloBurn for one bug-bash tester. It never gets a drive and never burns.
#   scripts/bugbash/run.sh <n> [scenario]   container holoburn-mock-<n>, port 8766+n, volume data-mock-<n>
#   scripts/bugbash/run.sh <n> --stop       remove the container and its volume
# Build the app image first (docker build -t holodisc-test .); this adds the test tools to it as holoburn-mock.
# HOLOBURN_MOCK_IMAGE=<image> uses that image as it is.
set -euo pipefail
cd "$(dirname "$0")/../.."
usage() { sed -n '2,6p' "$0" | cut -c3-; echo "Scenarios: $(cd app/mock_drive/scenarios && ls -- *.json | sed 's/\.json$//' | tr '\n' ' ')"; }

n="${1:-}"
scenario="${2:-mid-project}"
if ! [[ "$n" =~ ^[0-9]{1,2}$ ]]; then usage >&2; exit 2; fi
name="holoburn-mock-$n"
volume="data-mock-$n"
port=$((8766 + 10#$n))

if [ "$scenario" = "--stop" ]; then
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
  echo "Stopped $name"
  exit 0
fi
if ! [[ "$scenario" =~ ^[a-z0-9-]+$ ]] || [ ! -f "app/mock_drive/scenarios/$scenario.json" ]; then
  echo "No scenario '$scenario'." >&2; usage >&2; exit 2
fi

image="${HOLOBURN_MOCK_IMAGE:-}"
if [ -z "$image" ]; then
  image=holoburn-mock:latest
  docker build -q -t "$image" -f scripts/bugbash/Dockerfile . >/dev/null
fi

docker rm -f "$name" >/dev/null 2>&1 || true
# Same limits as docker-compose.mock.yaml. No --device, no --cap-add, no --privileged, only this machine can reach it.
docker run -d --name "$name" --memory 1536m --memory-swap 1536m --cpus 1.5 --pids-limit 512 \
  -p "127.0.0.1:$port:8765" -v "$volume:/data" -e TZ=UTC -e HOLOBURN_MOCK=1 \
  "$image" >/dev/null
url="http://127.0.0.1:$port"
for _ in $(seq 60); do
  curl -fsS "$url/api/mode" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "$url/api/mode" | grep -Eq '"mock": ?true' || { echo "$name did not come up as a mock:" >&2; docker logs --tail 30 "$name" >&2; exit 1; }
curl -fsS -X POST -H 'Content-Type: application/json' -d "{\"name\": \"$scenario\"}" "$url/api/mock/scenario" >/dev/null
echo "App: $url   Mock controls: $url/mock   Scenario: $scenario"
