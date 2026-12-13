# 사용: source deploy/env.sh
# 공식 바이너리로 설치한 도구만 사용합니다. 기존 Docker Desktop, ~/.docker, Homebrew는 건드리지 않습니다.
export INCIDENT_TOOLS="$HOME/.incident-tools"
export PATH="$INCIDENT_TOOLS/bin:$INCIDENT_TOOLS/lima/bin:$PATH"
export DOCKER_CONFIG="$INCIDENT_TOOLS/docker-config"
export COLIMA_HOME="$INCIDENT_TOOLS/colima"
export DOCKER_HOST="unix://$COLIMA_HOME/default/docker.sock"
export DEMO_VERSION=3.2.0

_INCIDENT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
export DEMO_DIR="${DEMO_DIR:-$_INCIDENT_ROOT/../opentelemetry-demo}"
export OTEL_COLLECTOR_CONFIG_EXTRAS="$_INCIDENT_ROOT/deploy/otelcol-config-incident.yml"

# Demo용 docker compose 래퍼
dc() {
  ( cd "$DEMO_DIR" && docker compose --env-file .env --env-file .env.override \
      -f compose.yaml -f compose.observability.yaml -f compose.extras.yaml \
      -f "$_INCIDENT_ROOT/deploy/compose.incident.yaml" "$@" )
}
