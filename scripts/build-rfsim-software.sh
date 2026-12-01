#!/usr/bin/env bash
# Build the pinned AgentRAN gNB and UE without USRP drivers or the optional E2 agent.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: bash $0 <agentran-upstream-directory>" >&2
    exit 2
fi
scripts=$(cd -- "$(dirname -- "$0")" && pwd)
upstream=$(cd -- "$1" && pwd)
workspace=$(mktemp -d)
trap 'rm -f -- "$workspace/Dockerfile.rfsim" "$workspace/compose.yml"; rmdir -- "$workspace"' EXIT
python3 "$scripts/make_rfsim_dockerfile.py" "$upstream/deploy/oai-ran/Dockerfile.gnb" "$workspace/Dockerfile.rfsim"

cat > "$workspace/compose.yml" <<YAML
services:
  software-gnb:
    image: agentran-repro-gnb:software
    build:
      context: "$upstream"
      dockerfile: "$workspace/Dockerfile.rfsim"
      target: oai-gnb
  software-nrue:
    image: agentran-repro-nrue:software
    build:
      context: "$upstream"
      dockerfile: "$workspace/Dockerfile.rfsim"
      target: oai-nr-ue
    depends_on:
      - software-gnb
YAML

compose=(docker compose)
if [[ -n ${DOCKER_COMPOSE_BIN:-} ]]; then
    compose=("$DOCKER_COMPOSE_BIN")
fi
"${compose[@]}" -p agentran-repro-software -f "$workspace/compose.yml" --progress plain build
