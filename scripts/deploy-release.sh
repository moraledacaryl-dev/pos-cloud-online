#!/usr/bin/env bash
set -Eeuo pipefail
# Private certification and deployment evidence must never inherit open permissions.
umask 077

APP_DIR="${APP_DIR:-/opt/pos-cloud-online}"
EXPECTED_COMMIT="${EXPECTED_COMMIT:-}"
TARGET_ENVIRONMENT="${TARGET_ENVIRONMENT:-}"
CONFIRM_DEPLOY="${CONFIRM_DEPLOY:-}"
EVIDENCE_DIR="${EVIDENCE_DIR:-/var/lib/hiddenoasis-pos/deploy-evidence}"
PUBLIC_BASE="${PUBLIC_BASE:-}"
ALLOW_ACCOUNTING_UNAVAILABLE="${ALLOW_ACCOUNTING_UNAVAILABLE:-false}"
CERTIFICATION_SCRIPT="${CERTIFICATION_SCRIPT:-scripts/production-certify.sh}"
DEPLOY_TARGET_GATE_SCRIPT="${DEPLOY_TARGET_GATE_SCRIPT:-scripts/deploy-target-gate.py}"

fail() {
  echo "DEPLOY FAIL: $*" >&2
  # Keep every readiness/health/target gate fail-closed. Once checkout is armed,
  # an explicit failure also invokes the existing rollback ERR handler before exit.
  if [[ "${DEPLOY_ROLLBACK_ARMED:-false}" == true ]]; then
    false
  fi
  exit 1
}
wait_for_http() {
  local url="$1"
  local attempts="${2:-60}"
  local attempt
  for ((attempt = 1; attempt <= attempts; attempt += 1)); do
    if curl -fsS --max-time 3 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "$url did not become ready after $attempts attempts" >&2
  return 1
}

# BEGIN APP_ARTIFACT_PERMISSION_HELPERS (also exercised by isolated tests)
# An administrative workflow may intentionally use umask 077. Restrict umask 022
# to nonsensitive application checkout/build operations, including rollback. Config,
# backup, certification and evidence operations retain their private umask.
app_artifact_command() (
  umask 022
  "$@"
)

verify_runtime_readability() {
  # Run as the actual service identity, not the root installer. Only check access;
  # do not import production settings, open a database, or print file contents.
  sudo -n -u hiddenoasis /usr/bin/python3 - "$APP_DIR" <<'PYVERIFY'
import os,stat,sys
from pathlib import Path
app=Path(sys.argv[1]); required=[app/'backend/alembic.ini',app/'backend/alembic/env.py',app/'backend/.venv/bin/alembic',app/'backend/.venv/bin/python',app/'frontend/package.json',app/'frontend/.next/BUILD_ID',app/'frontend/node_modules/next/dist/bin/next']
roots=[app/'backend/app',app/'backend/alembic',app/'backend/.venv',app/'frontend/.next',app/'frontend/node_modules',app/'frontend/public']
def require(path):
    mode=path.stat().st_mode
    access=os.R_OK | (os.X_OK if stat.S_ISDIR(mode) or mode & stat.S_IXUSR else 0)
    if not os.access(path,access,effective_ids=True):raise SystemExit('POS runtime artifact unreadable by service user')
def onerror(error):raise SystemExit('POS runtime directory inaccessible by service user')
for path in required:require(path)
for root in roots:
    require(root)
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=onerror):
        # Never inspect config/secret/data/cache content; only effective access on runtime artifacts.
        def eligible(name):return not (name.startswith('.env') or name in {'.git','cache','.cache','uploads','backups','secrets'} or name.endswith(('.db','.sqlite','.sqlite3','.dump','.key','.p12','.pfx')))
        dirs[:]=[name for name in dirs if eligible(name)]
        for name in dirs+[x for x in files if eligible(x)]:
            path=Path(directory)/name
            try:require(path)
            except FileNotFoundError:
                if not path.is_symlink():raise
print('POS_RUNTIME_SERVICE_USER_READABILITY: PASS')
PYVERIFY
}
# END APP_ARTIFACT_PERMISSION_HELPERS

wait_for_json_true() {
  local url="$1" key="$2" attempts="${3:-60}" attempt
  for ((attempt=1; attempt<=attempts; attempt+=1)); do
    if curl -fsS --max-time 3 "$url" 2>/dev/null | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get(sys.argv[1]) is True else 1)' "$key" 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  return 1
}

install_systemd_units() {
  install -o root -g root -m 0644 deploy/systemd/pos-backend.service /etc/systemd/system/pos-backend.service
  install -o root -g root -m 0644 deploy/systemd/pos-frontend.service /etc/systemd/system/pos-frontend.service
  install -o root -g root -m 0644 deploy/systemd/pos-sync-worker.service /etc/systemd/system/pos-sync-worker.service
  install -o root -g root -m 0644 deploy/systemd/pos-backup.service /etc/systemd/system/pos-backup.service
  install -o root -g root -m 0644 deploy/systemd/pos-backup.timer /etc/systemd/system/pos-backup.timer
  systemctl daemon-reload
}

run_production_backup() {
  systemctl reset-failed pos-backup.service >/dev/null 2>&1 || true
  systemctl start pos-backup.service
  [[ "$(systemctl show pos-backup.service --property=Result --value)" == 'success' ]] \
    || fail 'pos-backup.service did not complete successfully'
}

[[ "$CONFIRM_DEPLOY" == "YES" ]] || fail 'CONFIRM_DEPLOY must be exactly YES'
[[ "$EUID" -eq 0 ]] || fail 'deployment must run as root to manage canonical systemd units'
[[ "$TARGET_ENVIRONMENT" == "staging" || "$TARGET_ENVIRONMENT" == "production" ]] || fail 'TARGET_ENVIRONMENT must be staging or production'
[[ "$ALLOW_ACCOUNTING_UNAVAILABLE" == "true" || "$ALLOW_ACCOUNTING_UNAVAILABLE" == "false" ]] \
  || fail 'ALLOW_ACCOUNTING_UNAVAILABLE must be true or false'
if [[ -z "$PUBLIC_BASE" && "$TARGET_ENVIRONMENT" == "production" ]]; then
  PUBLIC_BASE='https://pos.hiddenoasis.app'
fi
[[ "$PUBLIC_BASE" =~ ^https://[^[:space:]]+$ ]] || fail 'PUBLIC_BASE must be the HTTPS URL for the selected environment'
[[ "$EXPECTED_COMMIT" =~ ^[0-9a-f]{40}$ ]] || fail 'EXPECTED_COMMIT must be a full 40-character lowercase commit SHA'
# The Actions environment label is not evidence of which actual server
# SERVER_HOST points to. Before backup, git switch, or systemd changes,
# verify the selected HTTPS origin and the backend's real runtime environment.
[[ -f "$DEPLOY_TARGET_GATE_SCRIPT" ]] || fail "deployment target gate not found: $DEPLOY_TARGET_GATE_SCRIPT"
python3 "$DEPLOY_TARGET_GATE_SCRIPT" validate-url
if ! curl -fsS --connect-timeout 3 --max-time 10 'http://127.0.0.1:8100/internal/healthz/details' \
    | python3 "$DEPLOY_TARGET_GATE_SCRIPT" validate-runtime; then
  fail "local backend environment identity check failed; refusing to change any service"
fi

[[ -d "$APP_DIR/.git" ]] || fail "not a Git checkout: $APP_DIR"

cd "$APP_DIR"
[[ -f "$CERTIFICATION_SCRIPT" ]] || fail "certification script not found: $CERTIFICATION_SCRIPT"
[[ -z "$(git status --porcelain)" ]] || fail 'deployment checkout is not clean'
git fetch --prune origin
git cat-file -e "$EXPECTED_COMMIT^{commit}" || fail 'release commit is not available from the configured repository'

PREVIOUS_COMMIT="$(git rev-parse HEAD)"
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
mkdir -p "$EVIDENCE_DIR"
EVIDENCE_FILE="$EVIDENCE_DIR/$EXPECTED_COMMIT.txt"

rollback_code() {
  local exit_code=$?
  if [[ $exit_code -eq 0 ]]; then return; fi
  # With errtrace (-E), a failed subshell can raise ERR in the subshell
  # AND again in its parent. Do not run destructive rollback twice.
  # The failed child propagates its exit status so the top-level trap
  # performs one restore of code, frontend build and systemd units.
  trap - ERR
  if (( BASH_SUBSHELL > 0 )); then return "$exit_code"; fi
  cd "$APP_DIR" || true
  echo "Deployment failed; restoring code commit $PREVIOUS_COMMIT" >&2
  app_artifact_command git switch --detach "$PREVIOUS_COMMIT" || true
  install_systemd_units || true
  (umask 022; cd backend && .venv/bin/python -m pip install -r requirements.lock) || true
  (umask 022; cd frontend && npm ci && npm run build) || true
  install -d -o hiddenoasis -g hiddenoasis -m 0750 frontend/.next/cache || true
  local rollback_ready=false
  if verify_runtime_readability && systemctl restart pos-backend && wait_for_json_true 'http://127.0.0.1:8100/healthz' ok 30 \
      && systemctl restart pos-sync-worker pos-frontend \
      && wait_for_json_true 'http://127.0.0.1:8100/readyz' sales_ready 30 \
      && { [[ "$ALLOW_ACCOUNTING_UNAVAILABLE" == true ]] || wait_for_json_true 'http://127.0.0.1:8100/readyz/integrations' integrations_ready 60; } \
      && wait_for_http 'http://127.0.0.1:3100/login' 30; then
    rollback_ready=true
  fi
  echo "POS_ROLLBACK_SERVICE_READY=$rollback_ready" >&2
  {
    echo "result=failed"
    echo "target_environment=$TARGET_ENVIRONMENT"
    echo "requested_commit=$EXPECTED_COMMIT"
    echo "restored_code_commit=$PREVIOUS_COMMIT"
    echo "restored_service_ready=$rollback_ready"
    echo "started_at=$STARTED_AT"
    echo "finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "note=Database migrations are forward-only during automated rollback; restore rehearsal policy governs schema rollback."
  } > "$EVIDENCE_FILE"
  exit "$exit_code"
}
trap rollback_code ERR

EXPECTED_COMMIT="$PREVIOUS_COMMIT" PUBLIC_BASE="$PUBLIC_BASE" \
  ALLOW_ACCOUNTING_UNAVAILABLE="$ALLOW_ACCOUNTING_UNAVAILABLE" CERTIFICATION_PHASE=predeploy bash "$CERTIFICATION_SCRIPT"
run_production_backup
DEPLOY_ROLLBACK_ARMED=true

app_artifact_command git switch --detach "$EXPECTED_COMMIT"
ACTUAL_COMMIT="$(git rev-parse HEAD)"
[[ "$ACTUAL_COMMIT" == "$EXPECTED_COMMIT" ]] || fail "checked out $ACTUAL_COMMIT instead of $EXPECTED_COMMIT"

# Avoid serving a changing virtual environment or a partially replaced Next.js build.
systemctl stop pos-frontend pos-sync-worker pos-backend

(
  umask 022
  cd backend
  python3.12 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements-dev.lock
  .venv/bin/ruff check app tests
  # Deployment is usually launched from an administrative shell that may have
  # sourced /etc/hiddenoasis/pos-backend.env. Unit tests must not inherit live
  # production mode, database URLs, credentials, or feature flags. CI also runs
  # against the application's deterministic defaults rather than live env state.
  env -i \
    PATH="$APP_DIR/backend/.venv/bin:$PATH" \
    HOME="${HOME:-/root}" \
    LANG="${LANG:-C.UTF-8}" \
    PYTHONPATH=. \
    .venv/bin/pytest -q
)
(
  umask 022
  cd frontend
  npm ci
  npm run test:ui
  npm run build
)

install -d -o hiddenoasis -g hiddenoasis -m 0750 frontend/.next/cache
verify_runtime_readability
install_systemd_units
systemctl enable pos-backup.timer
systemctl restart pos-backend
systemctl restart pos-sync-worker
systemctl restart pos-frontend
wait_for_http 'http://127.0.0.1:8100/healthz'
wait_for_http 'http://127.0.0.1:3100/login'
wait_for_json_true 'http://127.0.0.1:8100/readyz' sales_ready || fail 'POS sales readiness not confirmed'
if [[ "$ALLOW_ACCOUNTING_UNAVAILABLE" == false ]]; then
  wait_for_json_true 'http://127.0.0.1:8100/readyz/integrations' integrations_ready || fail 'POS integrations readiness not confirmed'
fi
for service in pos-backend pos-sync-worker pos-frontend; do
  [[ $(systemctl is-active "$service") == active ]] || fail "$service inactive after deployment"
done

EXPECTED_COMMIT="$EXPECTED_COMMIT" PUBLIC_BASE="$PUBLIC_BASE" \
  ALLOW_ACCOUNTING_UNAVAILABLE="$ALLOW_ACCOUNTING_UNAVAILABLE" CERTIFICATION_PHASE=postdeploy bash "$CERTIFICATION_SCRIPT"

{
  echo "result=passed"
  echo "target_environment=$TARGET_ENVIRONMENT"
  echo "deployed_commit=$EXPECTED_COMMIT"
  echo "previous_commit=$PREVIOUS_COMMIT"
  echo "started_at=$STARTED_AT"
  echo "finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "units=pos-backend,pos-sync-worker,pos-frontend"
  echo "certification=passed"
  echo "accounting_unavailable_accepted=$ALLOW_ACCOUNTING_UNAVAILABLE"
  echo "backup=completed-before-deploy"
} > "$EVIDENCE_FILE"

DEPLOY_ROLLBACK_ARMED=false
trap - ERR
echo "DEPLOY PASS: $EXPECTED_COMMIT"
