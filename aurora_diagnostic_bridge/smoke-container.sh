#!/usr/bin/env bash
set -euo pipefail

image=${1:?pass the built Diagnostic Bridge image}
volume=''
network=''
container=''
cleanup() {
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null; fi
  if [[ -n "$network" ]]; then docker network rm "$network" >/dev/null; fi
  if [[ -n "$volume" ]]; then docker volume rm "$volume" >/dev/null; fi
}
trap cleanup EXIT

volume=$(docker volume create)
docker run --rm --network none --mount "type=volume,src=$volume,dst=/data" "$image" \
  python -c 'from pathlib import Path; import os; os.umask(0o077); Path("/data/options.json").write_text("{}")'
network=$(docker network create --internal --subnet 172.30.32.0/24 "aurora-bridge-smoke-$$")
container=$(docker run -d --network "$network" --ip 172.30.32.3 \
  --cap-drop ALL --cap-add SETUID --cap-add SETGID --security-opt no-new-privileges \
  --mount "type=volume,src=$volume,dst=/data,readonly" "$image")

docker run --rm -i --network "$network" --ip 172.30.32.2 "$image" python - <<'PY'
import http.client
import json
import time


def get(path):
    conn = http.client.HTTPConnection('172.30.32.3', 8099, timeout=1)
    try:
        conn.request('GET', path)
        response = conn.getresponse()
        return response.status, json.load(response)
    finally:
        conn.close()


for attempt in range(20):
    try:
        assert get('/health') == (200, {'status': 'ok', 'api_version': 1, 'exit_status': 0})
        break
    except ConnectionRefusedError:
        time.sleep(0.1)
else:
    raise AssertionError('bridge did not start')

code, capabilities = get('/v1/capabilities')
assert code == 200 and capabilities['adb_client_build']
assert capabilities['targets']['kitchen_tv'] == {'configured': False, 'port': 5555}
assert get('/v1/targets/kitchen_tv/tcp') == (409, {'status': 'target_not_configured', 'exit_status': 2})
PY

docker exec -i -u 10001:10001 "$container" python - <<'PY'
import http.client
import os
from contextlib import closing
from pathlib import Path

status = dict(line.split(':', 1) for line in Path('/proc/1/status').read_text().splitlines() if ':' in line)
assert status['Uid'].split() == ['10001'] * 4
assert status['Gid'].split() == ['10001'] * 4
assert not status['Groups'].strip()
assert int(status['CapEff'], 16) == int(status['CapPrm'], 16) == 0
assert not os.access('/data/options.json', os.R_OK)
assert not Path('/var/run/docker.sock').exists()

with closing(http.client.HTTPConnection('127.0.0.1', 8099, timeout=2)) as conn:
    conn.request('GET', '/health', headers={'X-Forwarded-For': '172.30.32.2'})
    assert conn.getresponse().status == 403
PY

docker stop -t 2 "$container" >/dev/null
test "$(docker inspect --format '{{.State.ExitCode}}' "$container")" = 0
