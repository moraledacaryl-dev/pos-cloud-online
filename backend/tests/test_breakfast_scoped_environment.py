"""Canonical optional dedicated breakfast environment contract; synthetic files only."""
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
APP = 'pos'
OPTIONAL = f'EnvironmentFile=-/etc/hiddenoasis/{APP}-breakfast.env'
BASE = f'EnvironmentFile=/etc/hiddenoasis/{APP}-backend.env'


def test_only_canonical_backend_units_have_optional_dedicated_file():
    units = ROOT / 'deploy' / 'systemd'
    expected = {'accounting-backend.service'} if APP == 'accounting' else {'pos-backend.service', 'pos-sync-worker.service'}
    for unit in units.glob('*.service'):
        content = unit.read_text()
        if unit.name in expected:
            service = content.split('[Service]',1)[1].split('[Install]',1)[0]
            assert service.count(OPTIONAL)==1
            assert service.index(BASE)<service.index(OPTIONAL)
            assert 'User=hiddenoasis' in service
        else:
            assert OPTIONAL not in content
    assert all((units / name).is_file() for name in expected)


def test_optional_environment_file_missing_and_present_without_base_hash_change():
    with tempfile.TemporaryDirectory(prefix='scoped-breakfast-unit-') as directory:
        path=Path(directory);base=path/'base.env';dedicated=path/'breakfast.env';base.write_text('BASE_MARKER=original\n')
        original=hashlib.sha256(base.read_bytes()).hexdigest()
        unit=path/'synthetic-breakfast-env.service'
        unit.write_text('[Unit]\nDescription=Synthetic breakfast environment test\n[Service]\nType=oneshot\n'
                        +f'EnvironmentFile={base}\nEnvironmentFile=-{dedicated}\nExecStart=/usr/bin/true\n')
        analyzer=shutil.which('systemd-analyze')
        if analyzer:
            subprocess.run([analyzer,'verify','--man=no',str(unit)],check=True,capture_output=True)
        # Hosted CI must exercise real systemd's EnvironmentFile manager behavior as a non-owner.
        # Production deploy subprocess strips this flag, so never create synthetic units on production.
        if os.getenv('GITHUB_ACTIONS')=='true':
            sudo=shutil.which('sudo');run=shutil.which('systemd-run')
            assert sudo and run,'Hosted POS/Accounting unit test requires systemd and sudo'
            def invoke(active):
                code="import os,sys; assert os.getenv('BASE_MARKER')=='original'; assert (os.getenv('ACCOUNTING_POS_BREAKFAST_KEY')=='synthetic-only-breakfast-test-key')==(sys.argv[1]=='yes')"
                if APP=='pos':code+="; assert (os.getenv('ACCOUNTING_POS_BREAKFAST_URL')=='http://127.0.0.1:8000')==(sys.argv[1]=='yes')"
                subprocess.run([sudo,'-n',run,'--quiet','--wait','--pipe','--collect',f'--unit=hiddenoasis-synthetic-breakfast-{uuid4().hex}',
                    '--property=User=nobody',f'--property=EnvironmentFile={base}',f'--property=EnvironmentFile=-{dedicated}',
                    '/usr/bin/python3','-c',code,'yes' if active else 'no'],check=True,capture_output=True,timeout=30)
            invoke(False)
            source=path/'synthetic-value';source.write_text('ACCOUNTING_POS_BREAKFAST_KEY=synthetic-only-breakfast-test-key\n'+('ACCOUNTING_POS_BREAKFAST_URL=http://127.0.0.1:8000\n' if APP=='pos' else ''))
            subprocess.run([sudo,'-n','install','-o','root','-g','root','-m','0600',str(source),str(dedicated)],check=True)
            assert dedicated.stat().st_uid==0 and dedicated.stat().st_mode & 0o777==0o600
            invoke(True)
            dedicated.unlink()
            invoke(False)
        else:
            # Offline parser verifies the same optional directive even without a system manager.
            dedicated.write_text('ACCOUNTING_POS_BREAKFAST_KEY=synthetic-only-breakfast-test-key\n');dedicated.chmod(0o600)
            if analyzer:subprocess.run([analyzer,'verify','--man=no',str(unit)],check=True,capture_output=True)
            dedicated.unlink()
        assert hashlib.sha256(base.read_bytes()).hexdigest()==original
