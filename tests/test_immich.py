"""Run the programs of the VM with BusyBox sh and fake tools, and load its filter in a network namespace."""
import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = (ROOT / 'platform-resources.yml').read_text()
NAMES = re.findall(r'\{name: ([a-z-]+), image:', MANIFEST)
SHELL = [str(Path(shutil.which('busybox')).resolve()), 'sh']
# OpenRC gives these commands to a service through PATH.
OPENRC = {'ebegin': 'echo "begin $*"', 'eend': '[ "$1" = 0 ] || echo "failed $*"; exit "$1"', 'eerror': 'echo "error $*"'}
# The files of a test belong to the test user, so these tools drop the accounts.
SKIP_OPTIONS = 'while :; do case "$1" in --*|-f) shift ;; *) break ;; esac; done; exec "$@"'
INSTALL = 'n=; for a; do shift; if [ -n "$n" ]; then n=; continue; fi; case "$a" in -o|-g) n=1; continue ;; esac; set -- "$@" "$a"; done; exec /usr/bin/install "$@"'
# psql prints what `\echo` gives it only when the whole dump arrived. The second value is the answer to SELECT.
PODMAN = """case "$*" in
    *--interactive*) tee %s | sed -n 's/^.echo //p' ;;
    *SELECT*) printf '%s' ;;
esac"""
OPENSSL = '''case "$1" in
    req) while [ $# -gt 0 ]; do case "$1" in -keyout) echo KEY >"$2" ;; -out) echo "BEGIN own" >"$2" ;; esac; shift; done ;;
    x509) if [ "$2" = -out ]; then grep -m 1 BEGIN >"$3"; else grep -q BEGIN "$3" && echo 'Public Key Algorithm: ML-DSA-87'; fi ;;
esac'''


class VMTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='immich-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools, self.libexec, self.data = (self.root / name for name in ('bin', 'libexec', 'data'))
        self.run_dir, self.work = self.root / 'run/immich', self.root / 'run/immich-backup'
        for path in (self.tools, self.libexec, self.data, self.root / 'run', self.root / 'openrc'):
            path.mkdir()
        for name, body in OPENRC.items():
            (self.root / 'openrc' / name).write_text('#!/bin/sh\n%s\n' % body)
            (self.root / 'openrc' / name).chmod(0o755)
        for name in ('nft', 'wget', 'chown', 'sync', 'start-stop-daemon', 'pkill'):
            self.tool(name, 'exit 0')
        self.tool('podman', PODMAN % (self.root / 'sql', ''))
        self.tool('install', INSTALL)
        self.tool('openssl', OPENSSL)
        self.tool('unshare', SKIP_OPTIONS)
        self.tool('setpriv', SKIP_OPTIONS)
        self.tool('tailscale', 'echo 100.64.0.9')
        for path in (ROOT / 'vm').iterdir():
            text = path.read_text()
            for old, new in (('/etc/klokast-app.conf', self.root / 'klokast-app.conf'), ('/usr/local/bin/klokast-podman', self.tools / 'podman'),
                             ('/usr/local/libexec/immich', self.libexec), ('/run/immich-backup', self.work), ('run=/run/immich\n', 'run=%s\n' % self.run_dir),
                             ('PATH=/usr/sbin:', 'PATH=%s:/usr/sbin:' % self.tools), ('-g containers ', ''), ('-user stunnel', '-user %d' % os.getuid())):
                text = text.replace(old, str(new))
            (self.libexec / path.name).write_text(text)
            (self.libexec / path.name).chmod(0o755)
        self.settings()

    def settings(self, **settings):
        values = {'KLOKAST_DATA_DIR': self.data, 'KLOKAST_GATEWAY': '192.168.110.1', 'KLOKAST_TAILSCALE_PORT': '42006', 'KLOKAST_HOSTNAME': 'boxa-immich',
                  'KLOKAST_ROLE': 'active', 'KLOKAST_PEER': 'boxb-immich', 'KLOKAST_FEATURE_MACHINE_LEARNING': 'true', **settings}
        (self.root / 'klokast-app.conf').write_text(''.join('%s=%s\n' % item for item in values.items()))

    def tool(self, name, body):
        path = self.tools / name
        path.write_text('#!/bin/sh\nprintf "%%s|" %s "$@" >>%s\necho >>%s\n%s\n' % (name, self.root / 'calls', self.root / 'calls', body))
        path.chmod(0o755)

    def sh(self, text, data=''):
        (self.root / 'calls').write_text('')
        result = subprocess.run([*SHELL, '-c', text], input=data, capture_output=True, text=True, timeout=60,
                                env={'PATH': '%s:%s:/usr/sbin:/usr/bin:/sbin:/bin' % (self.tools, self.root / 'openrc')})
        self.calls = [line.split('|')[:-1] for line in (self.root / 'calls').read_text().splitlines()]
        self.started = {call[call.index('--name') + 1]: call for call in self.calls if call[:2] == ['podman', 'run']}
        return result

    def service(self, action='start', **settings):
        self.settings(**settings)
        return self.sh((self.libexec / 'immich.openrc').read_text() + '\n' + action)

    def function(self, program, call):
        """Call one function of a program."""
        self.work.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(exist_ok=True)
        (self.data / 'backup/state').mkdir(parents=True, exist_ok=True)
        (self.data / 'backup/copies').mkdir(exist_ok=True)
        return self.sh((self.libexec / program).read_text().split('\ncase "${1:-}" in')[0] + '\nsleep() { :; }\n' + call)

    def operation(self, name, data=''):
        """The answer of the operation, with the last line `ok` that the Platform adds to a success."""
        result = subprocess.run([*SHELL, str(self.libexec / 'operation'), name], input=data, capture_output=True, text=True, timeout=60)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.stdout + ('ok\n' if result.returncode == 0 else '')

    def files(self, *paths, text='x'):
        for path in paths:
            path = self.data / path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def dump(self, copy):
        self.files(copy + '/backups/immich-db-backup-1.sql.gz')
        (self.data / copy / 'backups/immich-db-backup-1.sql.gz').write_bytes(gzip.compress(b'CREATE TABLE asset ();\n'))

    def daemons(self):
        return [Path(call[call.index('--pidfile') + 1]).stem for call in self.calls if call[0] == 'start-stop-daemon']


class ActiveTest(VMTest):
    def test_each_image_of_the_manifest_runs_as_its_own_user_without_privileges(self):
        self.assertEqual(self.service().returncode, 0)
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
        self.service()
        volumes = {name: [call[i + 1].split(':') for i, word in enumerate(call) if word == '--volume'] for name, call in self.started.items()}
        holders = {}
        for name, entries in volumes.items():
            for source, _ in entries:
                holders.setdefault(source, set()).add(name)
        self.assertEqual(holders, {
            '%s/database' % self.data: {'postgres'}, '%s/postgres' % self.run_dir: {'postgres', 'server'},
            '%s/valkey' % self.run_dir: {'valkey', 'server'}, '%s/models' % self.data: {'machine-learning'},
            '%s/photos' % self.data: {'server'}})
        self.assertEqual({name for name, call in self.started.items() if '--network=none' in call}, {'postgres', 'valkey'})

    def test_machine_learning_is_a_parameter(self):
        self.assertEqual(self.service(KLOKAST_FEATURE_MACHINE_LEARNING='false').returncode, 0)
        self.assertNotIn('machine-learning', self.started)
        self.assertIn('IMMICH_CONFIG_MACHINE_LEARNING_ENABLED=false', self.started['server'])
        result = self.service(KLOKAST_FEATURE_MACHINE_LEARNING='maybe')
        self.assertEqual((result.returncode, self.calls), (1, []))
        self.assertIn("not true or false: 'maybe'", result.stdout)

    def test_the_service_refuses_to_start_without_a_data_disk_a_role_or_a_filter(self):
        for settings in ({'KLOKAST_DATA_DIR': ''}, {'KLOKAST_ROLE': ''}):
            self.assertEqual((self.service(**settings).returncode, self.calls), (1, []))
        self.tool('nft', 'echo "nft: bad rule" >&2; exit 1')
        result = self.service()
        self.assertEqual((result.returncode, self.started, self.daemons()), (1, {}, []))
        self.assertIn('nft: bad rule', result.stderr)

    def test_a_database_that_stops_fails_the_start_and_shows_its_log(self):
        self.tool('podman', 'case "$1" in exec) exit 1 ;; inspect) echo 3 ;; logs) echo "FATAL: the disk is full" ;; esac')
        result = self.service()
        self.assertEqual(result.returncode, 1)
        self.assertIn('postgres is not ready after 0 seconds and 3 restarts', result.stdout)
        self.assertIn('FATAL: the disk is full', result.stdout)
        self.assertNotIn('server', self.started)

    def test_a_server_that_does_not_answer_fails_the_start_at_the_deadline(self):
        text = (self.libexec / 'common').read_text()
        (self.libexec / 'common').write_text(text.replace('deadline=480', 'deadline=2'))
        self.tool('podman', 'case "$1" in inspect) echo 0 ;; logs) echo "migration runs" ;; esac')
        self.tool('wget', 'exit 1')
        result = self.service()
        self.assertEqual(result.returncode, 1)
        self.assertIn('server is not ready after 2 seconds and 0 restarts', result.stdout)
        self.assertIn('migration runs', result.stdout)

    def test_a_stop_ends_each_program_of_a_daemon(self):
        self.service()
        (self.work / 'serve.pid').write_text('77\n')
        self.tool('pgrep', 'exit 1')
        self.assertEqual(self.service('stop').returncode, 0)
        self.assertEqual([call[1:] for call in self.calls if call[0] == 'pkill'], [['-TERM', '-s', '77'], ['-KILL', '-s', '77']])
        self.assertEqual(list(self.work.glob('*.pid')), [])

    def test_the_database_stops_last(self):
        self.assertEqual(self.service('stop').returncode, 0)
        self.assertEqual([call[-1] for call in self.calls if call[1] == 'stop'], ['server', 'machine-learning', 'valkey', 'postgres'])

    def test_the_filter_loads_with_the_accounts_that_the_service_gives(self):
        self.service()
        call = next(call for call in self.calls if call[0] == 'nft')
        owners = {call[call.index('--name') + 1]: 99999 + int(call[call.index('--user') + 1].split(':')[0]) for call in self.started.values()}
        self.assertIn('server=%d' % owners['server'], call)
        self.assertIn('learning=%d' % owners['machine-learning'], call)
        # The account stunnel exists in the VM only.
        rules = self.root / 'rules.nft'
        rules.write_text((ROOT / 'vm/immich.nft').read_text().replace('"stunnel"', '101'))
        arguments = [str(rules) if word == '/etc/immich.nft' else word for word in call[1:]]
        shown = subprocess.run(['unshare', '-Urn', 'sh', '-c', 'nft "$@" && nft --json list ruleset', 'sh', *arguments],
                               capture_output=True, text=True, env=dict(os.environ, PATH=os.environ['PATH'] + ':/usr/sbin'))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        chains = {item['chain']['name']: item['chain']['policy'] for item in json.loads(shown.stdout)['nftables'] if 'chain' in item}
        # The Platform filters the incoming traffic in its own table: a flush would delete it.
        self.assertEqual(chains, {'output': 'drop'})
        self.assertNotIn('flush ruleset', rules.read_text())
        # Over IPv6 only neighbor discovery and the Tailscale of root leave: the rest is refused before the rule for TCP 443.
        lines = [line.strip() for line in rules.read_text().splitlines() if 'accept' in line or 'reject' in line or 'drop' in line]
        refused = lines.index('oifname "eth0" meta nfproto ipv6 reject with icmpx admin-prohibited')
        self.assertLess(refused, next(i for i, line in enumerate(lines) if 'tcp dport 443' in line))
        self.assertEqual([line for line in lines[:refused] if line.startswith('oifname "eth0"')], [
            'oifname "eth0" icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert } accept',
            'oifname "eth0" ip6 daddr 2000::/3 udp sport $tailscale_port udp dport { 3478, 41641-41651, 42000-43023 } '
            'meta skuid "root" accept'])
        self.assertIn('tailscale_port=42006', call)

    def test_the_active_box_serves_the_copy_and_keeps_its_key(self):
        self.assertEqual(self.service().returncode, 0)
        self.assertEqual(self.daemons(), ['serve'])
        key = self.data / 'backup/tls/key.pem'
        self.assertEqual((key.read_text(), key.stat().st_mode & 0o777), ('KEY\n', 0o600))
        self.service()
        self.assertNotIn('openssl', [call[0] for call in self.calls])

    def test_the_configurations_of_stunnel(self):
        self.files('backup/tls/peer.pem')
        self.tool('stunnel', 'exit 1')
        self.function('backup', 'sleep() { exit; }; serve')
        self.tool('rsync', 'exit 1')
        self.function('backup', 'copy')
        for name, role in (('serve.conf', 'accept = 8730'), ('fetch.conf', 'connect = 100.64.0.9:8730')):
            lines = (self.work / name).read_text().splitlines()
            for line in (role, 'verifyPeer = yes', 'sslVersionMin = TLSv1.3', 'ciphersuites = TLS_AES_256_GCM_SHA384', 'curves = SecP384r1MLKEM1024'):
                self.assertIn(line, lines)
            # stunnel refuses its global options in a section.
            section = lines.index('[backup]') if '[backup]' in lines else len(lines)
            for line in lines:
                if line.split(' ')[0] in ('syslog', 'debug', 'pid', 'foreground', 'output'):
                    self.assertLess(lines.index(line), section, line)

    def test_the_operations_of_the_manifest_are_the_operations_of_the_program(self):
        declared = set(re.findall(r'\{id: ([a-z-]+), input:', MANIFEST))
        self.assertEqual(declared, set(re.findall(r'^    ([a-z-]+)\) .* ;;$', (ROOT / 'vm/operation').read_text(), re.M)))
        self.assertEqual(self.operation('reboot'), 'unknown operation reboot\n')
        # The key of the copy is on the data disk, which keeps the number of its owner.
        self.assertIn('accounts:\n          - {name: stunnel, number: 2001}\n', MANIFEST)

    def test_health_of_the_active_box(self):
        self.service()
        self.assertIn('its certificate is missing here', self.operation('health'))
        self.files('backup/tls/peer.pem')
        (self.work / 'serve.log').write_text('Address already in use\n')
        self.assertIn('the copy service does not run: Address already in use', self.operation('health'))
        (self.work / 'stunnel/pid').write_text('7')
        self.assertTrue(self.operation('health').endswith('\nok\n'))
        self.tool('wget', 'exit 1')
        (self.work / 'library.log').write_text('Loading the dump\n')
        answer = self.operation('health')
        self.assertIn('Immich does not answer. Its start says: Loading the dump', answer)
        self.assertNotIn('ok\n', answer)

    def test_the_peer_certificate_is_one_certificate_of_the_other_vm(self):
        self.service()
        for text in ('no certificate', self.operation('certificate')):
            self.assertFalse(self.operation('peer-certificate', text).endswith('ok\n'), text)
            self.assertFalse((self.data / 'backup/tls/peer.pem').exists())
        self.assertTrue(self.operation('peer-certificate', 'BEGIN peer\nok\nboxb-immich: the operation certificate is complete.\n').endswith('ok\n'))
        self.assertEqual((self.data / 'backup/tls/peer.pem').read_text(), 'BEGIN peer\n')
        self.assertIn('Ask boxb-immich', self.operation('backup-now'))


class RoleTest(VMTest):
    """A box changes its role: the connector is removed and added again, and the data disk stays."""

    def test_a_passive_box_keeps_the_library_that_it_had_as_a_copy(self):
        self.files('photos/upload/a.jpg', 'photos/backups/immich-db-backup-1.sql.gz', 'photos/thumbs/.immich', 'photos/thumbs/u/a.webp', 'photos/encoded-video/u/a.mp4',
                   'photos/encoded-video/u/b-MP.mp4', 'database/PG_VERSION')
        self.assertEqual(self.service(KLOKAST_ROLE='passive').returncode, 0)
        self.assertEqual((self.started, self.daemons()), ({}, ['keep']))
        [date] = os.listdir(self.data / 'backup/copies')
        copy = self.data / 'backup/copies' / date
        self.assertEqual(sorted(str(p.relative_to(copy)) for p in copy.rglob('*') if p.is_file()),
                         ['backups/immich-db-backup-1.sql.gz', 'encoded-video/u/b-MP.mp4', 'thumbs/.immich', 'upload/a.jpg'])
        self.assertEqual((copy / 'upload/a.jpg').stat().st_ino, (self.data / 'backup/mirror/upload/a.jpg').stat().st_ino)
        self.assertEqual((copy / 'upload/a.jpg').stat().st_mode & 0o777, 0o444)
        self.assertEqual(os.listdir(self.data / 'previous'), ['database'])
        self.assertFalse((self.data / 'photos').exists() or (self.data / 'database').exists())
        # The next start changes nothing.
        self.assertEqual(self.service(KLOKAST_ROLE='passive').returncode, 0)
        self.assertEqual((os.listdir(self.data / 'previous'), os.listdir(self.data / 'backup/copies')), (['database'], [date]))

    def test_the_first_copy_after_a_change_keeps_the_photos_that_only_this_box_had(self):
        # Three originals: the other box has one with the same time, one with another time, and not the third.
        self.files('photos/upload/both.jpg', 'photos/library/again.jpg', 'photos/thumbs/.immich', 'photos/encoded-video/u/b-MP.mp4',
                   'photos/backups/immich-db-backup-1.sql.gz', 'database/PG_VERSION', 'backup/tls/peer.pem')
        self.files('photos/upload/only-here.jpg', text='only here')
        source = self.root / 'source'
        for name in ('upload/both.jpg', 'library/again.jpg', 'encoded-video/u/b-MP.mp4'):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.data / 'photos' / name, source / name)
        os.utime(source / 'library/again.jpg', (1, 1))
        self.dump('../source')
        # The real rsync with the options of the program: only the address becomes a local directory.
        self.tool('rsync', 'n=$#; while [ $n -gt 0 ]; do a=$1; shift; case "$a" in rsync://*) a=%s/${a#rsync://peer/photos/} ;; esac; '
                  'set -- "$@" "$a"; n=$((n - 1)); done; exec %s "$@"' % (source, shutil.which('rsync')))
        self.assertEqual(self.service(KLOKAST_ROLE='passive').returncode, 0)
        self.function('backup', 'cycle')
        self.assertFalse((self.data / 'backup/state/error').exists())
        originals = lambda: {p.name for p in (self.data / 'backup/kept').rglob('*') if p.is_file()}
        self.assertEqual(originals(), {'only-here.jpg'})
        self.assertFalse([p for p in (self.data / 'backup/copies').rglob('only-here.jpg')])
        self.assertRegex(self.operation('health'), 'Only this box has 1 files, [01] MiB')
        # The next nights change nothing, and neither does a second change of the roles.
        self.function('backup', 'cycle')
        self.files('photos/upload/both.jpg')
        self.assertEqual(self.service(KLOKAST_ROLE='passive').returncode, 0)
        self.function('backup', 'cycle')
        self.assertEqual(originals(), {'only-here.jpg'})
        # When the other box has the photo at last, nothing is left to keep.
        (source / 'upload/only-here.jpg').write_text('only here')
        self.function('backup', 'cycle')
        self.assertEqual(os.listdir(self.data / 'backup/kept'), [])
        self.assertNotIn('Only this box', self.operation('health'))

    def copies(self):
        for date in ('2026-12-01', '2026-12-02'):
            self.files('backup/copies/%s/upload/%s.jpg' % (date, date), 'backup/copies/%s/library/.immich' % date)
            self.dump('backup/copies/' + date)
        (self.data / 'backup/mirror').mkdir()

    def test_an_active_box_restores_its_newest_copy(self):
        self.copies()
        self.assertEqual(self.service().returncode, 0)
        # The service starts before the network, so a restore cannot delay it.
        self.assertEqual((self.started, self.daemons()), ({}, ['serve', 'library']))
        result = self.sh(str(self.libexec / 'library') + ' start')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / 'sql').read_text().splitlines()[1:], ['CREATE TABLE asset ();', '\\echo loaded'])
        self.assertEqual(sorted(self.started), sorted(NAMES))
        photos, copy = self.data / 'photos', self.data / 'backup/copies/2026-12-02'
        self.assertEqual((photos / 'upload/2026-12-02.jpg').stat().st_ino, (copy / 'upload/2026-12-02.jpg').stat().st_ino)
        self.assertNotEqual((photos / 'library/.immich').stat().st_ino, (copy / 'library/.immich').stat().st_ino)
        self.assertEqual(sorted(os.listdir(self.data)), ['backup', 'database', 'models', 'photos'])
        self.assertEqual(sorted(os.listdir(self.data / 'backup')), ['copies', 'state', 'tls'])
        # The next start does not restore again.
        self.service()
        self.assertEqual(self.daemons(), ['serve'])

    def test_a_restore_uses_the_newest_copy_with_a_dump(self):
        self.copies()
        self.files('backup/copies/2026-12-03/upload/new.jpg')
        self.service()
        self.assertIn('from the copy of 2026-12-02', self.sh(str(self.libexec / 'library') + ' start').stdout)

    def test_a_dump_that_does_not_load_changes_nothing_and_shows_the_error(self):
        self.copies()
        self.service()
        self.tool('podman', 'case "$*" in *psql*) cat >/dev/null; echo "ERROR: syntax error"; exit 3 ;; esac')
        result = self.sh(str(self.libexec / 'library') + ' start')
        self.assertEqual(result.returncode, 1)
        self.assertIn('ERROR: syntax error', result.stdout)
        self.assertNotIn('server', self.started)
        self.assertFalse((self.data / 'photos').exists() or (self.data / 'database').exists())
        # psql has no error when a damaged dump ends too early.
        self.tool('podman', PODMAN % (self.root / 'sql', ''))
        dump = self.data / 'backup/copies/2026-12-02/backups/immich-db-backup-1.sql.gz'
        dump.write_bytes(dump.read_bytes()[:-12])
        result = self.sh(str(self.libexec / 'library') + ' start')
        self.assertEqual((result.returncode, 'server' in self.started), (1, False))
        self.assertIn('The database does not take the dump', result.stdout)

    def test_a_restore_that_a_power_cut_stopped_between_the_two_moves_continues(self):
        self.copies()
        self.files('photos.new/upload/a.jpg', 'database/PG_VERSION')
        self.assertEqual(self.service().returncode, 0)
        self.assertEqual((self.daemons(), sorted(self.started)), (['serve'], sorted(NAMES)))
        self.assertTrue((self.data / 'photos/upload/a.jpg').exists())


class CopyTest(VMTest):
    def setUp(self):
        super().setUp()
        self.settings(KLOKAST_ROLE='passive', KLOKAST_HOSTNAME='boxb-immich', KLOKAST_PEER='boxa-immich')
        self.source = self.root / 'source'
        self.files('../source/upload/a.jpg')
        self.dump('../source')
        self.rsync()
        self.today = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')

    def rsync(self, end='exit 0'):
        """A fake rsync: it copies the whole source, as the real one does for the first copy."""
        self.tool('rsync', """for last; do from=$to; to=$last; done
            case "$from" in */backups/) cd %s/backups && cp -af . "$to" ;; *) cd %s && cp -af upload "$to" ;; esac
            %s""" % (self.source, self.source, end))

    def copy(self, call='cycle', peer=True):
        if peer:
            self.files('backup/tls/peer.pem')
        return self.function('backup', call)

    def state(self, name):
        return (self.data / 'backup/state' / name).read_text()

    def test_a_copy_is_complete_and_the_mirror_cannot_change_it(self):
        self.copy()
        self.assertFalse((self.data / 'backup/state/error').exists())
        copied = self.data / 'backup/copies' / self.today / 'upload/a.jpg'
        self.assertEqual((copied.stat().st_mode & 0o777, copied.stat().st_nlink), (0o444, 2))
        self.assertIn(['chown', 'root:root'], [call[:2] for call in self.calls])
        fetches = [call for call in self.calls if call[0] == 'rsync']
        # First the database, then the files.
        self.assertEqual([call[-2] for call in fetches], ['rsync://peer/photos/backups/', 'rsync://peer/photos/'])
        for call in self.calls:
            if call[0] == 'setpriv':
                for option in ('--reuid=stunnel', '--no-new-privs', '--inh-caps=-all', '--bounding-set=-all'):
                    self.assertIn(option, call)
        health = self.operation('health')
        self.assertIn('the last complete copy is 0 hours old: 2 files', health)
        self.assertTrue(health.endswith('ok\n'), health)

    def test_a_failed_copy_leaves_the_complete_copies_and_shows_the_native_error(self):
        self.copy()
        self.rsync('echo "rsync error: timeout in data send/receive (code 30)" >&2; exit 30')
        self.files('../source/upload/b.jpg')
        self.copy()
        self.assertFalse((self.data / 'backup/copies' / self.today / 'upload/b.jpg').exists())
        self.assertIn('the copy from boxa-immich stopped (rsync 30)', self.state('error'))
        self.assertIn('timeout in data send/receive (code 30)', self.operation('health'))
        # A file that went away during the copy is not an error, and the copy continues with the photos.
        self.rsync('exit 24')
        self.copy()
        self.assertTrue((self.data / 'backup/copies' / self.today / 'upload/b.jpg').exists())
        self.assertFalse((self.data / 'backup/state/error').exists())

    def test_a_copy_without_a_certificate_an_address_or_a_dump_says_what_is_missing(self):
        self.copy(peer=False)
        self.assertIn('no certificate of boxa-immich', self.state('error'))
        self.tool('tailscale', 'echo "no matching peer" >&2; exit 1')
        self.copy()
        self.assertIn('the Tailnet shows no machine boxa-immich: no matching peer', self.state('error'))
        self.tool('tailscale', 'echo 100.64.0.9')
        shutil.rmtree(self.source / 'backups')
        self.copy()
        self.assertIn('no database dump yet', self.state('error'))
        self.assertEqual(self.function('backup', 'dates').stdout, '')
        self.assertIn('there is no complete copy yet', self.operation('health'))
        self.assertFalse(self.operation('health').endswith('ok\n'))

    def wait(self):
        """The seconds that the service waits after its start, or after the copy of its start."""
        # `read` ends the service in the place of the wait.
        return int(self.copy('read() { echo "wait $3"; exit 0; }\nkeep').stdout.split('wait ')[1])

    def test_a_copy_that_loses_the_connection_continues_after_ten_minutes(self):
        for end in (5, 10, 12, 30, 35):
            self.rsync('exit %d' % end)
            self.assertEqual(self.wait(), 600, end)
            self.assertIn('The copy continues after 10 minutes', self.operation('health'))
        self.tool('tailscale', 'exit 1')
        self.assertEqual(self.wait(), 600)
        self.tool('tailscale', 'echo 100.64.0.9')
        # A full disk needs a person: the next copy is the copy of the night.
        self.rsync('exit 11')
        self.assertEqual(self.copy('cycle; echo "again $again"').stdout, 'again \n')
        self.assertNotIn('continues', self.state('error'))
        # The connection is back: the copy is complete, and the next one is the copy of the night.
        self.rsync()
        self.assertEqual(self.copy('again=600; cycle; echo "again $again"').stdout, 'again \n')
        self.assertFalse((self.data / 'backup/state/error').exists())

    def test_a_copy_that_a_stop_of_the_vm_interrupted_continues_at_the_start(self):
        self.copy()
        for left, copies in ((), 0), (('running',), 2), (('error',), 2):
            self.files(*('backup/state/' + name for name in left))
            self.wait()
            self.assertEqual(len([call for call in self.calls if call[0] == 'rsync']), copies, left)
            self.assertFalse((self.data / 'backup/state/running').exists())

    def test_an_old_copy_or_a_bad_check_is_a_health_failure(self):
        self.copy()
        now, old = time.time(), time.time() - 4 * 86400
        for name, text in (('complete', '%d\n2 files, 1 MiB\n1 copies\n%d' % (old, now)), ('complete', '%d\n2 files, 1 MiB\n1 copies\n%d' % (now, old)), ('check', '%d\nbad\nmissing or damaged: upload/a.jpg' % time.time())):
            good = self.state(name)
            self.files('backup/state/' + name, text=text)
            self.assertFalse(self.operation('health').endswith('ok\n'), name)
            self.files('backup/state/' + name, text=good)
            self.assertTrue(self.operation('health').endswith('ok\n'), name)

    def test_the_dates_that_expire(self):
        for month in range(1, 13):
            for day in (1, 2):
                (self.data / ('backup/copies/2025-%02d-%02d' % (month, day))).mkdir(parents=True)
        self.assertEqual(self.function('backup', 'expired').stdout.split(), ['2025-%02d-02' % month for month in range(8, 0, -1)])

    def test_a_copy_of_each_night_gives_always_twelve_months_of_history(self):
        program = re.search(r"awk '(.*?)'\n", (ROOT / 'vm/backup').read_text(), re.S).group(1)
        kept, first = [], datetime.date(2025, 1, 1)
        for number in range(730):
            kept.insert(0, first + datetime.timedelta(days=number))
            lines = ''.join('%s %d\n' % (day.isoformat(), (day - datetime.date(1970, 1, 1)).days) for day in kept)
            gone = subprocess.run([SHELL[0], 'awk', program], input=lines, capture_output=True, text=True, check=True).stdout.split()
            kept = [day for day in kept if day.isoformat() not in gone]
            ages = [(kept[0] - day).days for day in kept]
            self.assertEqual(ages[:7], list(range(min(7, number + 1))))
            self.assertLessEqual(len(kept), 7 + 5 + 13)
            if number >= 400:
                self.assertTrue(365 <= ages[-1] <= 396, ages)
                self.assertTrue(any(28 <= age <= 35 for age in ages), ages)
                self.assertLessEqual(max(b - a for a, b in zip(ages, ages[1:])), 31)

    def check(self, dates, wrong=False):
        good = hashlib.sha1(b'x').hexdigest()
        rows = ''.join('%s  upload/%s.jpg\\n' % ('0' * 40 if wrong else good, name) for name in ('a', 'b'))
        self.tool('podman', PODMAN % (self.root / 'sql', rows))
        for date in dates:
            self.dump('backup/copies/' + date)
        return self.function('backup', 'check')

    def test_the_check_reads_each_original(self):
        self.files('backup/copies/2026-12-02/upload/a.jpg', 'backup/copies/2026-12-02/upload/b.jpg')
        result = self.check(['2026-12-02'])
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1]), (0, '2 originals in the database of 2026-12-02, 0 missing or damaged'))
        result = self.check(['2026-12-02'], wrong=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('missing or damaged: upload/b.jpg', result.stdout)

    def test_the_check_accepts_a_photo_that_a_person_deleted_during_the_copy(self):
        self.files('backup/copies/2026-12-02/upload/a.jpg')
        self.assertEqual(self.check(['2026-12-02']).returncode, 1)
        self.files('backup/copies/2026-12-01/upload/b.jpg')
        self.assertEqual(self.check(['2026-12-01', '2026-12-02']).returncode, 0)

    def test_health_shows_the_time_of_the_check_which_can_be_older_than_the_copy(self):
        self.copy()
        self.files('backup/state/check', text='1798552440\ngood\n3 originals')
        self.assertIn('Last check of all photos, made each 30 days, at 2026-12-29 13:54 UTC: 3 originals.', self.operation('health'))

    def test_a_request_starts_a_copy(self):
        self.service(KLOKAST_ROLE='passive')
        self.assertTrue(self.operation('backup-now').endswith('ok\n'))


if __name__ == '__main__':
    unittest.main()
