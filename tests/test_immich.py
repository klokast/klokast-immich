"""Run the service of the VM with BusyBox sh and a fake Podman, and load its filter in a network namespace."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = (ROOT / 'vm/immich.openrc').read_text()
NAMES = re.findall(r'\{name: ([a-z-]+), image:', (ROOT / 'platform-resources.yml').read_text())
SHELL = [str(Path(shutil.which('busybox')).resolve()), 'sh']
# OpenRC gives these functions to a service. The deadline is short, and the files belong to the test user.
OPENRC = '''
ebegin() { echo "begin $*"; }
eend() { result=$1; shift; [ "$result" = 0 ] || echo "failed $*"; return "$result"; }
eerror() { echo "error $*"; }
sleep() { :; }
'''


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='immich-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = self.root / 'bin'
        self.tools.mkdir()
        for name in ('podman', 'nft', 'install', 'wget'):
            self.tool(name, 'exit 0')

    def tool(self, name, body):
        path = self.tools / name
        path.write_text('#!/bin/sh\nprintf "%%s|" %s "$@" >>%s\necho >>%s\n%s\n' % (name, self.root / 'calls', self.root / 'calls', body))
        path.chmod(0o755)

    def run_service(self, action='start', **settings):
        values = {'KLOKAST_DATA_DIR': '/var/lib/data/library', 'KLOKAST_GATEWAY': '192.168.110.1',
                  'KLOKAST_FEATURE_MACHINE_LEARNING': 'true', **settings}
        conf = self.root / 'klokast-app.conf'
        conf.write_text(''.join('%s=%s\n' % item for item in values.items()))
        text = SERVICE.replace('/etc/klokast-app.conf', str(conf)).replace('/usr/local/bin/klokast-podman', str(self.tools / 'podman'))
        (self.root / 'calls').write_text('')
        result = subprocess.run([*SHELL, '-c', OPENRC + text + '\n' + action], capture_output=True, text=True, timeout=60,
                                env={'PATH': str(self.tools) + ':/usr/bin:/bin'})
        self.calls = [line.split('|')[:-1] for line in (self.root / 'calls').read_text().splitlines()]
        self.started = {call[call.index('--name') + 1]: call for call in self.calls if call[:2] == ['podman', 'run']}
        return result

    def test_each_image_of_the_manifest_runs_as_its_own_user_without_privileges(self):
        self.assertEqual(self.run_service().returncode, 0)
        self.assertEqual(sorted(self.started), sorted(NAMES))
        users = set()
        for name, call in self.started.items():
            self.assertIn('localhost/%s:sealed' % name, call)
            for option in ('--pull=never', '--read-only', '--cap-drop=all', '--security-opt=no-new-privileges'):
                self.assertIn(option, call)
            users.add(call[call.index('--user') + 1])
        self.assertEqual(len(users), len(NAMES))
        self.assertNotIn('0:0', users)

    def test_only_the_server_has_the_sockets_and_the_photos(self):
        self.run_service()
        volumes = {name: [call[i + 1].split(':') for i, word in enumerate(call) if word == '--volume'] for name, call in self.started.items()}
        holders = {}
        for name, entries in volumes.items():
            for source, _ in entries:
                holders.setdefault(source, set()).add(name)
        self.assertEqual(holders, {
            '/var/lib/data/library/database': {'postgres'}, '/run/immich/postgres': {'postgres', 'server'},
            '/run/immich/valkey': {'valkey', 'server'}, '/var/lib/data/library/models': {'machine-learning'},
            '/var/lib/data/library/photos': {'server'}})
        self.assertEqual({name for name, call in self.started.items() if '--network=none' in call}, {'postgres', 'valkey'})

    def test_machine_learning_is_a_parameter(self):
        self.assertEqual(self.run_service(KLOKAST_FEATURE_MACHINE_LEARNING='false').returncode, 0)
        self.assertNotIn('machine-learning', self.started)
        self.assertIn('IMMICH_CONFIG_MACHINE_LEARNING_ENABLED=false', self.started['server'])
        result = self.run_service(KLOKAST_FEATURE_MACHINE_LEARNING='maybe')
        self.assertEqual((result.returncode, self.calls), (1, []))
        self.assertIn("not true or false: 'maybe'", result.stdout)

    def test_the_service_refuses_to_start_without_a_data_disk_or_a_filter(self):
        self.assertEqual((self.run_service(KLOKAST_DATA_DIR='').returncode, self.calls), (1, []))
        self.tool('nft', 'echo "nft: bad rule" >&2; exit 1')
        result = self.run_service()
        self.assertEqual((result.returncode, self.started), (1, {}))
        self.assertIn('nft: bad rule', result.stderr)

    def test_a_database_that_stops_fails_the_start_and_shows_its_log(self):
        self.tool('podman', 'case "$1" in exec) exit 1 ;; inspect) echo 3 ;; logs) echo "FATAL: the disk is full" ;; esac')
        result = self.run_service()
        self.assertEqual(result.returncode, 1)
        self.assertIn('postgres is not ready after 0 seconds and 3 restarts', result.stdout)
        self.assertIn('FATAL: the disk is full', result.stderr)
        self.assertNotIn('server', self.started)

    def test_a_server_that_does_not_answer_fails_the_start_at_the_deadline(self):
        self.tool('podman', 'case "$1" in inspect) echo 0 ;; logs) echo "migration runs" ;; esac')
        self.tool('wget', 'exit 1')
        result = self.run_service()
        self.assertEqual(result.returncode, 1)
        self.assertIn('server is not ready after 480 seconds and 0 restarts', result.stdout)
        self.assertIn('migration runs', result.stderr)

    def test_the_database_stops_last(self):
        self.assertEqual(self.run_service('stop').returncode, 0)
        self.assertEqual([call[-1] for call in self.calls if call[1] == 'stop'], ['server', 'machine-learning', 'valkey', 'postgres'])

    def test_the_filter_loads_with_the_accounts_that_the_service_gives(self):
        self.run_service()
        call = next(call for call in self.calls if call[0] == 'nft')
        owners = {call[call.index('--name') + 1]: 99999 + int(call[call.index('--user') + 1].split(':')[0]) for call in self.started.values()}
        self.assertIn('server=%d' % owners['server'], call)
        self.assertIn('learning=%d' % owners['machine-learning'], call)
        arguments = [str(ROOT / 'vm/immich.nft') if word == '/etc/immich.nft' else word for word in call[1:]]
        shown = subprocess.run(['unshare', '-Urn', 'sh', '-c', 'nft "$@" && nft --json list ruleset', 'sh', *arguments],
                               capture_output=True, text=True, env=dict(os.environ, PATH=os.environ['PATH'] + ':/usr/sbin'))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        chains = {item['chain']['name']: item['chain']['policy'] for item in json.loads(shown.stdout)['nftables'] if 'chain' in item}
        self.assertEqual(chains, {'input': 'drop', 'forward': 'drop', 'output': 'drop'})


if __name__ == '__main__':
    unittest.main()
