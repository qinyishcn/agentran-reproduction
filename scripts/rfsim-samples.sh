#!/usr/bin/env bash
set -euo pipefail
out=$1
mkdir -p "$out"
traffic=agentran-dl-traffic
interval='\[[[:space:]]*[0-9]+\].*sec .*bits/sec.*ms'
for _ in {1..90}; do
    samples=$(docker logs "$traffic" 2>&1 | grep -Ec "$interval" || true)
    if (( samples >= 40 )); then
        break
    fi
    sleep 1
done
if (( samples < 40 )); then
    docker logs --tail 20 "$traffic" >&2
    exit 1
fi
docker logs --timestamps agentran-scheduler 2>&1 | grep -E 'We have a policy|Updating scheduler config|Successfully updated scheduler configuration|Error' > "$out/agent-actions.log"
docker logs --timestamps agentran-oai-gnb 2>&1 | grep -E 'Lua [UD]L scheduler loaded|Lua DL scheduler config|Updated scheduler config|mlockall\(\) failed' > "$out/gnb-application.log"
docker logs --timestamps "$traffic" 2>&1 | grep -E "Starting DL iperf3|$interval" > "$out/agent-traffic.log"
docker exec agentran-l2-manager cat /app/shared-state/subintents.json > "$out/l2-subintents.json"
docker stop --time 2 agentran-scheduler "$traffic" >/dev/null

set_cap() {
    local cap=$1
    local tag=$2
    curl --silent --show-error --fail --max-time 10 \
        --header 'Content-Type: application/json' \
        --data "{\"fwa_value\":$cap,\"mtc_value\":$cap,\"reasoning\":\"fixed cap control\"}" \
        http://10.71.0.140:8000/api/v1/scheduler-config > "$out/$tag-control.json"
    python3 -c 'import json, sys; assert json.load(open(sys.argv[1]))["status"] == "success"' "$out/$tag-control.json"
}

set_cap 100 warmup
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
docker start "$traffic" >/dev/null
ready=0
for _ in {1..24}; do
    if docker logs --since "$since" "$traffic" 2>&1 | grep -E "$interval" >/dev/null; then
        ready=1
        break
    fi
    sleep 1
done
if [[ $ready != 1 ]]; then
    docker logs --tail 20 "$traffic" >&2
    exit 1
fi

# Keep the same reverse UDP flow through all conditions. Each block contains
# 2 s of settling and 8 s of measurement after the control response.
index=0
for cap in 1 3 3 1 1 3; do
    index=$((index+1))
    set_cap "$cap" "trial-${index}-cap-${cap}"
    sleep 10
done

docker logs --timestamps --since "$since" "$traffic" 2>&1 | grep -E "Starting DL iperf3|$interval" > "$out/fixed-traffic.log"
docker logs --timestamps --since "$since" agentran-oai-gnb 2>&1 | grep 'Lua DL scheduler config' > "$out/fixed-gnb.log"
