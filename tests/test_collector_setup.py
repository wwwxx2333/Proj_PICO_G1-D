"""Real ACLs in a temporary tree; account/sudo/password actions are simulated."""

import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('setfacl') and shutil.which('getfacl'), 'ACL tools required')
class CollectorSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.user_home = self.root / 'unitree'
        self.project = self.user_home / 'Proj/Proj_PICO_G1-D'
        self.prefix = self.user_home / 'miniconda3/envs/pico_g1d'
        self.project.mkdir(parents=True)
        self.env = os.environ.copy()
        self.env.update(COLLECTOR_TEST_ROOT=str(self.root), COLLECTOR_TEST_BUSY='',
                        COLLECTOR_TEST_SUDO_ALLOWED='', COLLECTOR_TEST_CHECK_FAIL='')
        self.env['PATH'] = str(self.root / 'bin') + os.pathsep + self.env['PATH']
        script = (ROOT / 'deploy/setup_pc2_collector.sh').read_text()
        script = script.replace('/home/unitree', str(self.user_home))
        self.write(self.project / 'deploy/setup_pc2_collector.sh', script)
        self.write(self.project / 'deploy/check_pc2_collector.py', '# fixture\n')
        for relative in ('g1d_pico/input.py', 'deploy/run_pc2_base.sh',
                         'deps/teleimager/src/code.py', '.local/sdk2-arm64/lib/library.so',
                         '.local/https/cert.pem', '.local/https/key.pem',
                         '.local/recording_spool/episode_fixture/metadata.json',
                         'logs/runtime/previous.log'):
            self.write(self.project / relative, 'fixture\n')
        self.write(self.user_home / 'private.txt', 'private fixture\n')
        self.write(self.user_home / 'Proj/OtherProject/private.txt', 'private fixture\n')
        self.write(self.user_home / 'miniconda3/envs/tv/bin/python', 'private fixture\n')
        self.write(self.user_home / 'unitree_eai_environment/private.txt', 'private fixture\n')
        self.write(self.root / 'outside.txt', 'outside fixture\n')
        (self.project / 'deps/link').symlink_to(self.root / 'outside.txt')
        self.executable('bin/uname', 'echo aarch64')
        # nobody is only used as an existing NSS name for temporary ACL entries.
        # All identity and account mutations are intercepted by these fake tools.
        self.uid = subprocess.check_output(['/usr/bin/id', '-u', 'nobody'], text=True).strip()
        self.executable('bin/id', f'''case "$*" in
-un) echo unitree ;;
-u\ nobody) echo {self.uid} ;;
-gn\ nobody) echo nobody ;;
nobody) [[ -f "$COLLECTOR_TEST_ROOT/account" ]] ;;
*) exit 2 ;;
esac''')
        self.executable('bin/ss', 'if [[ -n $COLLECTOR_TEST_BUSY ]]; then echo LISTEN; fi')
        # These must never be reached directly; sudo below handles them.
        for name in ('adduser', 'usermod', 'passwd'):
            self.executable('bin/' + name, 'exit 99')
        self.executable('bin/sudo', '''printf '%s\n' "$*" >> "$COLLECTOR_TEST_ROOT/actions"
case "$1" in
-v) exit 0 ;;
-l)
  if [[ -n $COLLECTOR_TEST_SUDO_ALLOWED ]]; then echo '(ALL) ALL'; exit 0; fi
  echo 'User nobody is not allowed to run sudo on fixture.' >&2; exit 1 ;;
adduser) touch "$COLLECTOR_TEST_ROOT/account"; exit 0 ;;
usermod|chown) exit 0 ;;
passwd) touch "$COLLECTOR_TEST_ROOT/password-enabled"; exit 0 ;;
-H)
  [[ $2 == -u && $3 == nobody ]] || exit 99
  shift 3; exec "$@" ;;
getfacl|setfacl|find|mkdir|chmod|touch) exec "$@" ;;
*) echo "Unexpected sudo command: $*" >&2; exit 99 ;;
esac''')
        self.executable(str(self.prefix.relative_to(self.root) / 'bin/python'), '''if [[ $1 == - ]]; then
  cat >/dev/null
  echo PREFLIGHT_FIXTURE
  exit 0
fi
if [[ -n $COLLECTOR_TEST_CHECK_FAIL ]]; then echo CHECK_FAILED_FIXTURE >&2; exit 2; fi
echo CHECK_OK_FIXTURE''')

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def executable(self, relative, body):
        path = self.root / relative
        self.write(path, '#!/usr/bin/env bash\nset -e\n' + body + '\n')
        path.chmod(0o755)

    def run_setup(self, *args):
        return subprocess.run(['bash', 'deploy/setup_pc2_collector.sh', *args, 'nobody'],
                              cwd=self.project, env=self.env, capture_output=True, text=True, timeout=10)

    def acl(self, path):
        return subprocess.check_output(['getfacl', '-cpn', str(path)], text=True)

    def test_only_code_read_and_runtime_write_are_granted(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'user:{self.uid}:r--', self.acl(self.project / 'deploy/run_pc2_base.sh'))
        self.assertIn(f'user:{self.uid}:r-x', self.acl(self.prefix / 'bin/python'))
        self.assertIn(f'user:{self.uid}:--x', self.acl(self.user_home))
        self.assertIn(f'user:{self.uid}:---', self.acl(self.user_home / 'private.txt'))
        self.assertIn(f'user:{self.uid}:---', self.acl(self.user_home / 'Proj/OtherProject'))
        self.assertIn(f'user:{self.uid}:---', self.acl(self.user_home / 'miniconda3/envs/tv'))
        self.assertIn(f'user:{self.uid}:---', self.acl(self.user_home / 'unitree_eai_environment'))
        self.assertIn(f'user:{self.uid}:rwx', self.acl(self.project / '.local'))
        self.assertTrue((self.project / '.local').stat().st_mode & stat.S_ISVTX)
        self.assertIn(f'user:{self.uid}:rw-', self.acl(self.project / '.local/control_session.lock'))
        self.assertIn(f'user:{self.uid}:rw-', self.acl(self.project / 'deps/teleimager/cam_config_client.yaml'))
        self.assertNotIn(f'user:{self.uid}:', self.acl(self.root / 'outside.txt'))
        actions = (self.root / 'actions').read_text()
        self.assertLess(actions.index('check_pc2_collector.py'), actions.index('passwd nobody'))
        self.assertTrue((self.root / 'password-enabled').exists())
        self.assertIn('COLLECTOR READY', result.stdout)

    def test_unrelated_existing_account_is_not_changed(self):
        (self.root / 'account').touch()
        result = self.run_setup()
        self.assertEqual(result.returncode, 2)
        self.assertIn('was not created by this setup', result.stderr)
        self.assertFalse((self.root / 'actions').exists())

    def test_sudo_policy_grant_stops_before_permission_changes_or_password(self):
        self.env['COLLECTOR_TEST_SUDO_ALLOWED'] = '1'
        result = self.run_setup()
        self.assertEqual(result.returncode, 2)
        self.assertIn('Existing sudo policy grants', result.stderr)
        self.assertNotIn(f'user:{self.uid}:', self.acl(self.project))
        self.assertFalse((self.root / 'password-enabled').exists())

    def test_permission_or_import_failure_does_not_enable_new_password(self):
        self.env['COLLECTOR_TEST_CHECK_FAIL'] = '1'
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CHECK_FAILED_FIXTURE', result.stderr)
        self.assertFalse((self.root / 'password-enabled').exists())

    def test_check_only_and_busy_teleop_do_not_mutate(self):
        result = self.run_setup('--check')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / 'actions').exists())
        self.env['COLLECTOR_TEST_BUSY'] = '1'
        result = self.run_setup()
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.root / 'actions').exists())

    def test_a_partial_setup_can_be_resumed_for_its_own_account(self):
        self.env['COLLECTOR_TEST_CHECK_FAIL'] = '1'
        self.assertNotEqual(self.run_setup().returncode, 0)
        self.env['COLLECTOR_TEST_CHECK_FAIL'] = ''
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actions = (self.root / 'actions').read_text()
        self.assertEqual(actions.count('adduser --disabled-password'), 1)


if __name__ == '__main__':
    unittest.main()
