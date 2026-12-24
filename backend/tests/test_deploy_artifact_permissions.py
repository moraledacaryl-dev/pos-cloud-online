"""Synthetic canonical mode test; no access to production app, DB or service."""
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

SCRIPT=Path(__file__).resolve().parents[2]/'scripts'/'deploy-release.sh'
if not SCRIPT.is_file():SCRIPT=Path(__file__).with_name('deploy-release.sh')  # isolated review workspace


def test_privileged_deployer_artifact_and_rollback_modes_pass_non_owner_access():
    script=SCRIPT.read_text()
    helpers=script.split('# BEGIN APP_ARTIFACT_PERMISSION_HELPERS',1)[1].split('# END APP_ARTIFACT_PERMISSION_HELPERS',1)[0]
    helpers=helpers.split('\n',1)[1]
    # Original incident reproduced: a restrictive wrapper creates owner-only files.
    # Both new application and code-rollback checkout/build commands now use mode 022.
    with tempfile.TemporaryDirectory(prefix='pos-mode-fixture-',dir='/tmp') as tmp:
        root=Path(tmp);root.chmod(0o755)
        fixture='''set -euo pipefail
umask 077
printf bad > "$1/restricted"
app_artifact_command bash -c 'mkdir "$1/deploy"; printf synthetic > "$1/deploy/source.py"; mkdir "$1/rollback"; printf synthetic > "$1/rollback/source.py"' -- "$1"
printf private > "$1/private-evidence"
'''
        subprocess.run(['bash','-c',helpers+'\n'+fixture,'--',str(root)],check=True)
        assert stat.S_IMODE((root/'restricted').stat().st_mode)==0o600
        assert stat.S_IMODE((root/'private-evidence').stat().st_mode)==0o600
        for d in ('deploy','rollback'):
            assert stat.S_IMODE((root/d).stat().st_mode)==0o755
            assert stat.S_IMODE((root/d/'source.py').stat().st_mode)==0o644
        # A real non-owner check is mandatory on hosted CI's Ubuntu runner. Local tool
        # sandboxes without sudo validate modes but cannot impersonate another UID.
        sudo=shutil.which('sudo')
        capable=bool(sudo and subprocess.run([sudo,'-n','-u','nobody','/usr/bin/true'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0)
        if os.getenv('GITHUB_ACTIONS')=='true':assert capable,'Hosted runner must exercise an actual non-owner UID'
        if capable:
            def test_read(path):return subprocess.run([sudo,'-n','-u','nobody','/usr/bin/test','-r',str(path)]).returncode==0
            assert not test_read(root/'restricted') and not test_read(root/'private-evidence')
            assert test_read(root/'deploy/source.py') and test_read(root/'rollback/source.py')
            # Exercise the actual service-user guard under a real alternate UID,
            # using only a synthetic application tree. Unreadable private env is excluded.
            for rel in ('backend/app/main.py','backend/alembic/env.py','backend/alembic.ini',
                        'backend/.venv/bin/alembic','backend/.venv/bin/python',
                        'frontend/package.json','frontend/.next/BUILD_ID',
                        'frontend/node_modules/next/dist/bin/next','frontend/public/sample.txt'):
                artifact=root/rel;artifact.parent.mkdir(parents=True,exist_ok=True);artifact.write_text('synthetic');artifact.chmod(0o644)
                for parent in artifact.parents:
                    if parent==root:break
                    parent.chmod(0o755)
            (root/'backend/.env').write_text('synthetic-private');(root/'backend/.env').chmod(0o600)
            source=root/'backend/app/main.py';source.chmod(0o600)
            probe=helpers.replace('sudo -n -u hiddenoasis','sudo -n -u nobody')+'\nAPP_DIR="$1"; verify_runtime_readability'
            assert subprocess.run(['bash','-c',probe,'--',str(root)],capture_output=True).returncode!=0
            source.chmod(0o644)
            assert subprocess.run(['bash','-c',probe,'--',str(root)],capture_output=True).returncode==0


def test_canonical_restart_guard_and_rollback_readiness_contract():
    s=SCRIPT.read_text()
    rollback=s.split('rollback_code() {',1)[1].split('trap rollback_code ERR',1)[0]
    deploy=s.split('run_production_backup\n',1)[1]
    assert 'app_artifact_command git switch --detach "$PREVIOUS_COMMIT"' in rollback
    assert '(umask 022; cd backend' in rollback and '(umask 022; cd frontend' in rollback
    assert 'verify_runtime_readability && systemctl restart pos-backend' in rollback
    assert "wait_for_json_true 'http://127.0.0.1:8100/readyz' sales_ready" in rollback
    assert 'restored_service_ready=$rollback_ready' in rollback
    assert 'app_artifact_command git switch --detach "$EXPECTED_COMMIT"' in deploy
    assert deploy.index('verify_runtime_readability')<deploy.index('systemctl restart pos-backend')
    assert "wait_for_http 'http://127.0.0.1:3100/login'" in deploy
    assert "wait_for_json_true 'http://127.0.0.1:8100/readyz/integrations' integrations_ready" in deploy
    assert 'for service in pos-backend pos-sync-worker pos-frontend' in deploy
    assert 'database downgrade' not in rollback
    subprocess.run(['bash','-n',str(SCRIPT)],check=True)


def test_exact_rollback_handler_records_restored_service_readiness():
    source=SCRIPT.read_text()
    helpers=source.split('# BEGIN APP_ARTIFACT_PERMISSION_HELPERS',1)[1].split('# END APP_ARTIFACT_PERMISSION_HELPERS',1)[0].split('\n',1)[1]
    rollback='rollback_code() {'+source.split('rollback_code() {',1)[1].split('trap rollback_code ERR',1)[0]
    fail_function='fail() {'+source.split('fail() {',1)[1].split('\nwait_for_http()',1)[0]
    for ready in ('yes','no'):
        with tempfile.TemporaryDirectory(prefix='pos-rollback-fixture-') as tmp:
            root=Path(tmp);(root/'backend/.venv/bin').mkdir(parents=True);(root/'frontend').mkdir()
            fake_python=root/'backend/.venv/bin/python';fake_python.write_text('#!/usr/bin/env bash\numask >> "$APP_DIR/modes"\n');fake_python.chmod(0o755)
            mock=r'''set -Eeuo pipefail
umask 077
APP_DIR="$1"; export APP_DIR
EXPECTED_COMMIT=new-fixture; PREVIOUS_COMMIT=old-fixture; TARGET_ENVIRONMENT=production; STARTED_AT=synthetic; ALLOW_ACCOUNTING_UNAVAILABLE=false
EVIDENCE_FILE="$APP_DIR/evidence"; READY="$2"
git() { umask >> "$APP_DIR/modes"; }
install_systemd_units() { return 0; }
npm() { umask >> "$APP_DIR/modes"; }
install() { return 0; }
verify_runtime_readability() { [[ "$READY" == yes ]]; }
systemctl() { return 0; }
wait_for_json_true() { return 0; }
wait_for_http() { return 0; }
'''
            result=subprocess.run(['bash','-c',helpers+'\n'+mock+'\n'+fail_function+'\n'+rollback+'\ntrap rollback_code ERR\nDEPLOY_ROLLBACK_ARMED=true\nfalse || fail "synthetic readiness rejection"','--',str(root),ready],capture_output=True)
            assert result.returncode==1
            evidence=(root/'evidence').read_text()
            assert 'restored_code_commit=old-fixture' in evidence
            assert 'restored_service_ready='+('true' if ready=='yes' else 'false') in evidence
            assert 'Database migrations are forward-only' in evidence
            assert all(line=='0022' for line in (root/'modes').read_text().splitlines())
            assert stat.S_IMODE((root/'evidence').stat().st_mode)==0o600
