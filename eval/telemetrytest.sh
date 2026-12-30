#!/usr/bin/env bash
# Offline telemetry fixtures only: no provider, process inspection or real state.
# Run with either bash; JARVIS_TEST_PYTHON=/usr/bin/python3 selects stock Python
# (TELEMETRY_PYTHON remains supported).
# Telemetry: the ledger and reducer. Producers: the real producers (bin/jarvis, its hooks,
# host launch scripts, the OpenCode plugins under node when installed, merge and the
# headless supervisor) in throwaway repos with fake CLIs and hosts; nothing reaches a model.
#   eval/telemetrytest.sh [Class[.test_name] ...]   only those
set -u
{
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-telemetrytest.XXXXXX")" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc"
export JARVIS_HOST=headless JARVIS_MODELS_REFRESH_H=0
unset REX_BLOCK TMUX TMUX_PANE SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID ULTRON_SESSION_ID JARVIS_ROLE JARVIS_RUN JARVIS_BRIEF CLAUDECODE CLAUDE_CODE_SESSION_ID JARVIS_VERIFY_CONTEXT
mkdir -p "$HOME" "$JARVIS_HOME" "$CLAUDE_CONFIG_DIR"
py=${JARVIS_TEST_PYTHON:-${TELEMETRY_PYTHON:-python3}}
"$py" -I -B - "$here/../plugins/jarvis/skills/setup/templates/handoffs/bin" "$tmp" "$BASH" "$@" <<'PY'
import concurrent.futures
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import unittest

BIN, TMP, BASH = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3]
HELPER = BIN / 'jarvis-telemetry.py'
spec = importlib.util.spec_from_file_location('telemetry', HELPER)
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)


class Telemetry(unittest.TestCase):
    def setUp(self):
        self.root = TMP / self._testMethodName
        self.root.mkdir()
        self.home = self.root / 'home'
        self.n = 0

    def ledger(self, now=10000, root=None, hook=False):
        return t.Ledger(root or self.root, self.home, now, hook)

    def emit(self, event, at=10000, **kw):
        self.n += 1
        payload = dict(event=event, observed_at_ms=at, event_id='e-%d' % self.n)
        payload.update(kw)
        return self.ledger(at).emit(payload)

    def start(self, native='worker-a', spawned=1, at=1000, **kw):
        data = dict(native_run=native, role='worker', agent='codex', source='registry',
                    brief='handoffs/briefs/task.md', binding={'spawned_epoch': spawned})
        data.update(kw)
        self.emit('run.start', at, **data)
        return self.events()[-1]['run_id']

    def events(self, root=None, scope='local'):
        r = t.read_events(root or self.root, scope, self.home)
        self.assertTrue(r['ok'], r)
        return r['events']

    def invoke(self, command, payload=None, *args, root=None):
        p = subprocess.run([sys.executable, '-I', '-B', str(HELPER), command, '--root', str(root or self.root), '--home', str(self.home)] + list(args),
                           input=json.dumps(payload) if payload is not None else '', text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_01_schema_and_empty_read(self):
        self.assertEqual(self.events(), [])
        self.assertFalse((self.root / 'handoffs').exists())
        self.ledger().directory.mkdir(parents=True)
        self.assertEqual(self.events(), [])
        self.emit('tap.observed', tap={'received_at_ms': 10, 'valid_window': False, 'save_status': 'no-window'})
        e = self.events()[0]
        self.assertEqual(set(e), set(t.FIELDS))
        self.assertEqual(set(e['tap']), set(t.SUBFIELDS['tap']))
        self.assertIsNone(e['role'])
        for payload in [dict(event='bad'), dict(event='turn.start', source='bad'), dict(event='turn.start', quality='bad'),
                        dict(event='turn.start', active_sec=float('nan')), dict(event='turn.start', observed_at_ms=-1),
                        dict(event='turn.start', invocation=True), dict(event='tap.observed', tap={'valid_window': 1}),
                        dict(event='provider.limit', limit={'code': 'prompt-secret'}), dict(event='usage.observed', usage={'mode': 'delta'}),
                        dict(event='turn.start', brief='../escape'), dict(event='turn.start', prompt='secret'),
                        dict(event='run.start', binding={'spawned_epoch': -1}), dict(event='turn.start', model='x' * 17000),
                        dict(event='turn.start', v=2)]:
            with self.assertRaises((ValueError, TypeError)):
                self.ledger().emit(payload)
        self.emit('model.observed', agent='codex', model='default')
        self.assertIsNone(self.events()[-1]['model'])
        self.emit('model.observed', agent='opencode', model='vendor/model')
        self.assertEqual(self.events()[-1]['provider'], 'vendor')
        self.emit('model.observed', agent='unsupported')
        self.assertIsNone(self.events()[-1]['provider'])

    def test_02_parallel_appenders(self):
        def append(i):
            return self.invoke('emit', {'event': 'telemetry.gap', 'event_id': 'parallel-%d' % i})
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(append, range(48)))
        self.invoke('sync-runs')
        rows = self.events()
        self.assertEqual(len(rows), 48)
        data = (self.ledger().directory / 'events.jsonl').read_bytes()
        self.assertEqual(len(data.splitlines()), 48)
        self.assertTrue(data.endswith(b'\n'))
        for path in self.ledger().directory.rglob('*'):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600, path.name)

    def test_03_crash_suffix_duplicate_replay(self):
        self.emit('telemetry.gap')
        ledger = self.ledger()
        path = ledger.directory / 'events.jsonl'
        original = path.read_bytes()
        with path.open('ab') as f:
            f.write(b'{"event":"crash-secret')
        ledger.spool(t.envelope({'event': 'telemetry.gap', 'event_id': 'replayed'}, 10000))
        self.invoke('read')
        self.assertEqual(len(self.events()), 2)
        self.assertTrue(path.read_bytes().startswith(original))
        q = (ledger.directory / 'quarantine.log').read_text()
        self.assertNotIn('crash-secret', q)
        self.assertEqual(len(q.splitlines()), 1)
        with path.open('ab') as f:
            f.write(original)
        read = t.read_events(self.root, jarvis_home=self.home)
        self.assertEqual(len(read['events']), 2)
        self.assertEqual(read['coverage']['duplicates'], 1)
        self.assertEqual(read['coverage']['quarantined'], 1)
        # Simulate process death after durable append, before state/unlink.
        env = t.envelope({'event': 'telemetry.gap', 'event_id': 'journal'}, 10000)
        ledger.spool(env)
        with t.locked(ledger.directory):
            checkout, bindings = ledger.metadata()
            e = env['event']
            e['checkout_id'] = checkout
            ledger.put(ledger.directory / 'transaction.json', {'events': [e], 'bindings': bindings, 'consumed': [t.digest(env['event']['event_id']) + '.json']})
            ledger.append(ledger.directory, [e])
        ledger.replay()
        self.assertEqual(len(self.events()), 3)
        self.assertFalse((ledger.directory / 'transaction.json').exists())
        self.assertEqual(list((ledger.directory / 'pending').iterdir()), [])

    def test_04_timeout_read_only_and_mirror_retry(self):
        self.emit('telemetry.gap')
        ledger = self.ledger(hook=True)
        with t.locked(ledger.directory):
            out = ledger.emit({'event': 'provider.limit', 'event_id': 'lock-pending', 'limit': {'kind': 'rate', 'status_code': 429}})
            self.assertTrue(out['pending'])
            self.assertIn('local_lock_timeout', out['warnings'])
        before = (ledger.directory / 'events.jsonl').read_bytes()
        snap = t.read_events(self.root, jarvis_home=self.home)
        self.assertEqual(snap['coverage']['pending'], 1)
        self.assertEqual((ledger.directory / 'events.jsonl').read_bytes(), before)
        machine = t.ledger_path(self.root, 'machine', self.home)
        mirror, free = ledger.replay_mirror, []
        def replay_mirror():
            with t.locked(ledger.directory, 0):  # raises when replay still holds the local lock
                free.append(True)
            return mirror()
        ledger.replay_mirror = replay_mirror
        with t.locked(machine):
            ledger.replay()
            self.assertIn('mirror_unavailable', ledger.warnings)
        self.assertEqual(free, [True], 'the wait for the machine lock never keeps the local one')
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(len(list((ledger.directory / 'mirror-pending').glob('*.json'))), 1)
        self.invoke('read')
        self.assertEqual(len(self.events(scope='machine')), 1)
        self.assertEqual(list((ledger.directory / 'mirror-pending').iterdir()), [])

    def test_05_mirror_redaction_and_separate_checkouts(self):
        for index in range(2):
            root = self.root / ('checkout-%d' % index)
            root.mkdir()
            l = self.ledger(root=root)
            l.emit({'event': 'run.start', 'native_run': 'terminal-secret', 'role': 'worker', 'agent': 'claude', 'source': 'registry',
                    'brief': 'handoffs/briefs/brief-secret.md', 'binding': {'spawned_epoch': 1, 'native_session': 'session-secret'}})
            l.emit({'event': 'provider.limit', 'native_run': 'terminal-secret', 'limit': {'episode_id': 'episode-secret', 'kind': 'quota', 'code': 'RESOURCE_EXHAUSTED', 'evidence': 'structured'}})
            l.emit({'event': 'claude.activity', 'native_run': 'terminal-secret', 'activity': {'kind': 'request', 'evidence_at_ms': 10000}})
            l.emit({'event': 'turn.start', 'native_run': 'terminal-secret'})
        rows = self.events(scope='machine')
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({e['checkout_id'] for e in rows}), 2)
        data = json.dumps(rows)
        for secret in ('terminal-secret', 'session-secret', 'brief-secret', 'episode-secret', str(self.root)):
            self.assertNotIn(secret, data)
        for e in rows:
            for k in ('brief', 'native_run', 'session_key', 'source_key', 'generation', 'handoff', 'usage', 'turn_id'):
                self.assertIsNone(e[k])
            self.assertEqual(len(e['run_id']), 64)

    def test_06_corrupt_and_unsupported_rows(self):
        self.emit('telemetry.gap')
        path = self.ledger().directory / 'events.jsonl'
        with path.open('ab') as f:
            f.write(b'{broken}\n{"v":2}\nnull\n{"v":1,"event":NaN}\n')
        r = self.invoke('read')
        self.assertEqual(len(r['events']), 1)
        self.assertEqual(r['coverage']['malformed'], 3)
        self.assertEqual(r['coverage']['unsupported'], 1)
        self.assertFalse(r['ok'])
        self.assertEqual(self.invoke('health')['local']['coverage']['malformed'], 3)

    def test_07_worker_identity_and_resume(self):
        first = self.start(generation='g1')
        self.emit('invocation.start', 2000, native_run='worker-a', generation='g2', binding={'spawned_epoch': 1})
        e = self.events()[-1]
        self.assertEqual((e['run_id'], e['invocation']), (first, 2))
        self.emit('invocation.start', 2100, native_run='worker-a', generation='g2', binding={'spawned_epoch': 1})
        self.assertEqual(len([e for e in self.events() if e['event'] == 'invocation.start']), 1)
        self.emit('turn.start', 2200, native_run='worker-a', generation='g1')
        self.assertEqual(self.events()[-1]['source_key'], 'late_generation')
        self.assertIsNone(self.events()[-1]['run_id'])
        self.emit('run.end', 3000, native_run='worker-a', generation='g2', outcome='closed')
        second = self.start(spawned=10, at=10000)
        self.assertNotEqual(first, second)
        third = self.start(native='worker-b', spawned=10, at=10000)
        self.assertEqual(len({first, second, third}), 3)
        self.emit('invocation.start', 11000, native_run='worker-b', generation='initial', invocation=1)
        self.assertEqual(self.events()[-1]['invocation'], 1)
        self.assertEqual(self.events()[-1]['run_id'], third)
        self.assertEqual({e['brief'] for e in self.events() if e['event'] == 'run.start'}, {'handoffs/briefs/task.md'})
        # Identical source IDs in different attempts cannot collapse.
        for epoch in (1, 10):
            self.ledger(10000).emit({'event': 'usage.observed', 'source_key': 'same-native-id', 'native_run': 'worker-a', 'binding': {'spawned_epoch': epoch}})
        ids = [p.name for p in (self.ledger().directory / 'pending').glob('*.json')]
        self.assertEqual(len(ids), 1)

    def test_08_early_ambiguous_expired_binding(self):
        self.emit('turn.start', 1000, native_run='early', generation='launch')
        self.assertEqual(self.events(), [])
        self.start(native='early', spawned=3, at=3000, generation='launch')
        turn = [e for e in self.events() if e['event'] == 'turn.start'][0]
        self.assertEqual(turn['observed_at_ms'], 1000)
        self.assertIsNotNone(turn['run_id'])
        self.emit('turn.start', 10000, native_run='never')
        self.ledger(309999).replay()
        self.assertFalse(any(e['native_run'] == 'never' for e in self.events()))
        self.ledger(310000).replay()
        diag = [e for e in self.events() if e['native_run'] == 'never'][0]
        self.assertEqual((diag['event'], diag['run_id'], diag['role']), ('telemetry.gap', None, None))
        self.start(native='ambiguous', spawned=20, at=20000)
        self.start(native='ambiguous', spawned=21, at=21000)
        self.emit('turn.start', 22000, native_run='ambiguous')
        self.ledger(322000).replay()
        self.assertEqual(self.events()[-1]['source_key'], 'ambiguous_binding')
        # More than two seconds of skew cannot bind.
        self.emit('turn.start', 1000, native_run='too-early')
        self.start(native='too-early', spawned=4, at=4000)
        self.assertFalse(any(e['event'] == 'turn.start' and e['native_run'] == 'too-early' for e in self.events()))

    def test_08b_closing_a_merged_run_adds_nothing(self):
        self.start()
        self.emit('run.end', 3000, native_run='worker-a', outcome='merged')
        self.emit('run.end', 60000, native_run='worker-a', outcome='closed')
        self.ledger(400000).replay()
        self.assertEqual([(e['event'], e['outcome']) for e in self.events()], [('run.start', None), ('run.end', 'merged')])

    def test_09_leads_clear_supersession_worker_rejection(self):
        worker = self.start()
        self.emit('run.start', 1500, native_run='worker-a', agent='codex', role='lead', source='registry',
                  binding={'verified': True, 'lead_generation': 'bad'})
        self.assertEqual(self.events()[-1]['source_key'], 'worker_cannot_bind_lead')
        lead = dict(agent='claude', role='lead', source='hook', native_run='lead-terminal')
        binding = dict(verified=True, native_session='session-one', association='lead-terminal')
        self.emit('run.start', 2000, binding=binding, **lead)
        run = self.events()[-1]['run_id']
        self.emit('run.start', 2100, binding=binding, **lead)
        self.assertEqual(len([e for e in self.events() if e['role'] == 'lead']), 1)
        cleared = dict(binding, clear=True, native_session='session-two')
        self.emit('run.start', 2200, binding=cleared, **lead)
        self.emit('run.start', 2250, binding=dict(binding, native_session='session-two'), **lead)
        self.assertEqual(len([e for e in self.events() if e['role'] == 'lead']), 1)
        self.emit('turn.start', 2300, native_run='lead-terminal', binding={'native_session': 'session-two'})
        self.assertEqual(self.events()[-1]['run_id'], run)
        self.emit('run.start', 3000, binding=dict(binding, native_session='session-three'), **lead)
        newer = self.events()[-1]['run_id']
        self.assertNotEqual(newer, run)
        self.assertEqual(len([e for e in self.events() if e['outcome'] == 'superseded']), 1)
        self.emit('turn.start', 3100, run_id=worker, role='lead')
        self.ledger(303100).replay()
        self.assertIsNone(self.events()[-1]['run_id'])
        self.emit('run.start', 4000, agent='agy', role='lead', source='registry', binding={'verified': True, 'lead_generation': 'new'})
        self.emit('run.start', 3500, agent='agy', role='lead', source='registry', binding={'verified': True, 'lead_generation': 'old'})
        self.assertEqual(self.events()[-1]['source_key'], 'late_lead_generation')
        self.emit('run.start', 5000, agent='agy', role='lead', binding={'lead_generation': 'unverified'})
        self.assertEqual(self.events()[-1]['source_key'], 'unverified_lead')

    def test_10_idempotent_turn_transitions(self):
        run = self.start(agent='agy')
        for at in (2000, 2500, 3000):
            self.ledger(at).emit({'transition': 'PreInvocation', 'native_run': 'worker-a', 'observed_at_ms': at})
        duplicate = {'transition': 'PreInvocation', 'native_run': 'worker-a', 'observed_at_ms': 3000, 'source_key': 'repeated-working'}
        self.ledger(3000).emit(duplicate)
        for at in (4000, 4500):
            self.ledger(at).emit({'transition': 'stop', 'native_run': 'worker-a', 'observed_at_ms': at})
        self.ledger(4600).emit(duplicate)
        rows = self.events()
        turns = [e for e in rows if e['event'].startswith('turn.')]
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]['observed_at_ms'], 2000)
        reduced = t.reduce_runs(rows + rows, 10000)[run]
        self.assertEqual(reduced['hook_turn_sec'], 2)
        self.emit('turn.start', 5000, native_run='worker-a')
        self.emit('turn.pause', 6000, native_run='worker-a')
        self.emit('turn.start', 7000, native_run='worker-a')
        self.emit('turn.end', 9000, native_run='worker-a')
        reduced = t.reduce_runs(self.events(), 10000)[run]
        self.assertEqual(reduced['active_sec'], 3)
        self.assertIn('missing_resume', reduced['coverage'])
        self.emit('turn.start', 10000, native_run='worker-a', turn_id='native')
        self.emit('turn.end', 11000, native_run='worker-a', turn_id='native')
        self.emit('turn.start', 10000, native_run='worker-a', turn_id='native')
        self.assertEqual(len([e for e in self.events() if e['turn_id'] == 'native']), 2)

    def test_11_reducer_union_pause_clock_and_lifetimes(self):
        run = self.start(generation='g1')
        self.emit('invocation.start', 1000, native_run='worker-a', generation='g1', invocation=1)
        self.emit('invocation.start', 1000, native_run='worker-a', generation='g1', invocation=1)
        self.assertEqual(len([e for e in self.events() if e['event'] == 'invocation.start']), 1)
        # Overlapping native requests union to [2, 8]; pause [4, 6] on A
        # is covered by B, so this still totals six seconds.
        for kind, at, turn in [('start', 2000, 'a'), ('start', 3000, 'b'), ('pause', 4000, 'a'), ('resume', 6000, 'a'), ('end', 7000, 'b'), ('end', 8000, 'a')]:
            self.emit('turn.' + kind, at, native_run='worker-a', turn_id=turn)
        for at, sec in ((3000, 2), (6000, 5), (9000, 8)):
            self.emit('usage.observed', at, native_run='worker-a', timing_basis='cli_lifetime', active_sec=sec)
        self.emit('invocation.end', 9000, native_run='worker-a', timing_basis='cli_lifetime', active_sec=8)
        self.emit('invocation.start', 10000, native_run='worker-a', generation='g2')
        self.emit('usage.observed', 12000, native_run='worker-a', timing_basis='cli_lifetime', active_sec=2)
        reduced = t.reduce_runs(self.events(), 15000)[run]
        self.assertEqual(reduced['working_intervals'], [[2000, 8000]])
        self.assertEqual(reduced['hook_turn_sec'], 6)
        self.assertEqual(reduced['cli_lifetime_sec'], 10)
        self.assertEqual(reduced['wall_sec'], 14)
        self.assertTrue(reduced['open'])  # invocation exit is not run end
        self.emit('turn.start', 13000, native_run='worker-a', turn_id='unfinished')
        self.emit('claude.activity', 14000, native_run='worker-a', activity={'kind': 'heartbeat', 'evidence_at_ms': 14000})
        reduced = t.reduce_runs(self.events(), 1000000)[run]
        self.assertEqual(reduced['active_sec'], 7)
        self.assertIn('missing_turn_close', reduced['coverage'])
        self.emit('turn.start', 18000, native_run='worker-a', turn_id='regression')
        self.emit('turn.end', 17000, native_run='worker-a', turn_id='regression')
        self.assertIn('clock_regression', t.reduce_runs(self.events(), 20000)[run]['coverage'])
        self.emit('run.end', 21000, native_run='worker-a', outcome='merged')
        reduced = t.reduce_runs(self.events(), 30000)[run]
        self.assertFalse(reduced['open'])
        self.assertEqual(reduced['wall_sec'], 20)

    def test_12_native_reorder_and_model_merge_reduction(self):
        run = self.start()
        self.emit('turn.end', 4000, native_run='worker-a', turn_id='native')
        self.emit('turn.start', 2000, native_run='worker-a', turn_id='native')
        self.emit('model.observed', 2100, native_run='worker-a', model='model-a', model_source='observed')
        self.emit('model.observed', 3100, native_run='worker-a', model='model-b', model_source='observed')
        self.emit('provider.limit', 3200, native_run='worker-a', limit={'kind': 'quota'})
        for at in (5000, 5100):
            self.emit('handoff.merged', at, native_run='worker-a', handoff={'path': 'handoffs/merged/task.md', 'merge_id': 'merge-a', 'status': 'done'})
        result = t.reduce_runs(self.events(), 6000)[run]
        self.assertEqual(result['active_sec'], 2)
        self.assertNotIn('clock_regression', result['coverage'])
        self.assertEqual(len(result['model_switches']), 2)
        self.assertEqual(len(result['limits']), 1)
        self.assertEqual(len(result['handoffs']), 1)
        self.emit('handoff.merged', 5200, handoff={'merge_id': 'merge-b', 'attributed_run_ids': [run]})
        self.assertEqual(len(t.reduce_runs(self.events(), 6000)[run]['handoffs']), 2)
        self.assertIsNone(result['handoffs'][0]['review_outcome'])
        result = t.reduce_runs(self.events(), 3000)[run]
        self.assertTrue(result['open'])
        self.assertEqual(result['active_sec'], 0)

    def test_13_legacy_registry_import(self):
        records = self.root / 'handoffs/.jarvis/runs'
        records.mkdir(parents=True)
        (records / 'attempt-a').write_text('run: attempt-a\nspawned: 1\nended: 8\nstate: closed\noutcome: failed\nagent: codex\nmodel: default\nbrief: handoffs/briefs/task.md\nheadless_invocation: 2\n')
        (records / 'attempt-b').write_text('run: attempt-b\nspawned: 3\nstate: running\nagent: agy\nbrief: handoffs/briefs/task.md\n')
        self.invoke('sync-runs')
        self.invoke('sync-runs')
        rows = self.events()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(e['quality'] == 'legacy' for e in rows))
        self.assertFalse(any(e['event'].startswith('turn.') for e in rows))
        self.assertEqual({e['outcome'] for e in rows}, {None, 'failed'})
        runs = t.reduce_runs(rows, 10000)
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(r['active_sec'] is None for r in runs.values()))
        self.assertTrue(any(r['wall_sec'] == 7 for r in runs.values()))

    def test_14_safe_paths_and_atomic_targets(self):
        target = self.root / 'target'
        target.mkdir()
        (self.root / 'handoffs').symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.ledger().emit({'event': 'telemetry.gap'})
        self.assertEqual(list(target.iterdir()), [])
        (self.root / 'handoffs').unlink()
        self.emit('telemetry.gap')
        directory = self.ledger().directory
        for name in ('write.lock', 'events.jsonl', 'checkout.json', 'bindings.json'):
            path = directory / name
            data = path.read_bytes()
            path.unlink()
            path.symlink_to(target / 'victim')
            with self.assertRaises((ValueError, OSError)):
                self.ledger().emit({'event': 'telemetry.gap'})
            path.unlink()
            path.write_bytes(data)
        self.assertFalse((target / 'victim').exists())
        with self.assertRaises(ValueError):
            self.ledger(root=self.root / '..')

    def test_15_shell_adapter_and_dispatch(self):
        script = 'set -u; . "$1/lib/telemetry.sh"; telemetry_emit --root "$2"'
        fake = self.root / 'fake'
        fake.mkdir()
        env = dict(os.environ, PATH=str(fake))
        p = subprocess.run([BASH, '-c', script, 'test', str(BIN), str(self.root)], input='{}', text=True, capture_output=True, env=env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        (fake / 'python3').write_text('#!/bin/sh\necho unexpected\necho unexpected >&2\nexit 7\n')
        (fake / 'python3').chmod(0o700)
        p = subprocess.run([BASH, '-c', script, 'test', str(BIN), str(self.root)], input='{}', text=True, capture_output=True, env=env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        preserve = 'set -u; . "$1/lib/telemetry.sh"; (exit 7); telemetry_sync_runs --root "$2"; exit $?'
        p = subprocess.run([BASH, '-c', preserve, 'test', str(BIN), str(self.root)], capture_output=True, env=env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (7, b'', b''))
        # Actual early sourcing, without config/HOST/ROOT initialized.
        p = subprocess.run([BASH, str(BIN / 'jarvis'), 'hook', 'event', 'invalid'], input='{}', text=True, capture_output=True, env=env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        source = (BIN / 'jarvis').read_text()
        self.assertIn('band) cmd_band "$@" ;;', source)
        # Run dispatcher with isolated stubs; tests argument propagation, not grep alone.
        fixture = self.root / 'fixture'
        (fixture / 'lib').mkdir(parents=True)
        shutil.copyfile(BIN / 'jarvis', fixture / 'jarvis')
        for name in ('defaults core hosts host-superset host-ultron host-tmux host-rex host-headless lead band status spawn leftovers runs merge doctor budget watch fable hooks usage lock ui').split():
            (fixture / 'lib' / (name + '.sh')).write_text('')
        shutil.copyfile(BIN / 'lib/telemetry.sh', fixture / 'lib/telemetry.sh')
        (fixture / 'lib/core.sh').write_text('host_pick() { :; }\n')
        (fixture / 'lib/band.sh').write_text('cmd_band() { printf "band:%s:%s\\n" "${1:-}" "${2:-}"; }\n')
        (fixture / 'lib/status.sh').write_text('cmd_status() { echo status-ok; }\n')
        env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ['PATH'])
        for command, expected in ((['band', '--provider', 'openai'], 'band:--provider:openai\n'), (['status'], 'status-ok\n')):
            p = subprocess.run([BASH, str(fixture / 'jarvis')] + command, cwd=str(fixture), env=env, capture_output=True, text=True)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, expected, ''))
        # Working adapter also executes -I -B and uses the explicit early root/home.
        env = dict(os.environ, JARVIS_HOME=str(self.home))
        p = subprocess.run([BASH, '-c', script, 'test', str(BIN), str(self.root)], input='{"event":"tap.observed"}', text=True, capture_output=True, env=env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        self.assertEqual(len(self.events()), 1)

    def test_16_filters_health_and_short_writes(self):
        self.emit('telemetry.gap', 1000)
        self.emit('tap.observed', 2000)
        r = self.invoke('read', None, '--since-ms', '1500', '--until-ms', '2500', '--event', 'tap.observed')
        self.assertEqual(len(r['events']), 1)
        self.assertTrue(self.invoke('health')['ok'])
        original = t.os.write
        try:
            def short(fd, data):
                return original(fd, data[:3])
            t.os.write = short
            self.emit('telemetry.gap', 3000)
        finally:
            t.os.write = original
        self.assertEqual(len(self.events()), 3)

    def test_17_source_identity_and_machine_read_guard(self):
        for index in range(2):
            root = self.root / ('checkout-%d' % index)
            root.mkdir()
            ledger = self.ledger(root=root)
            payload = {'event': 'provider.limit', 'agent': 'codex', 'source_key': 'same-request', 'generation': 'same-generation'}
            first = ledger.emit(payload)
            second = ledger.emit(payload)
            self.assertEqual(first['event_id'], second['event_id'])
            self.assertEqual(len(self.events(root)), 1)
        rows = self.events(scope='machine')
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({e['event_id'] for e in rows}), 2)
        leaked = dict(rows[0], event_id=t.digest('bad-mirror'), brief='handoffs/private.md')
        path = t.ledger_path(self.root, 'machine', self.home) / 'events.jsonl'
        with path.open('ab') as f:
            f.write(t.dump(leaked) + b'\n')
        result = t.read_events(self.root, 'machine', self.home)
        self.assertEqual(len(result['events']), 2)
        self.assertEqual(result['coverage']['malformed'], 1)
        self.assertNotIn('private.md', json.dumps(result))

    def test_18_transaction_faults_and_pending_identity(self):
        for stage in ('append', 'bindings', 'mirror'):
            root = self.root / stage
            root.mkdir()
            ledger = self.ledger(root=root)
            ledger.emit({'event': 'run.start', 'source': 'registry', 'role': 'worker', 'agent': 'claude', 'native_run': 'worker', 'binding': {'spawned_epoch': 1}})
            put, append = ledger.put, ledger.append
            def broken_put(path, value):
                put(path, value)
                if (stage == 'bindings' and path.name == 'bindings.json') or (stage == 'mirror' and path.parent.name == 'mirror-pending'):
                    raise OSError('injected crash')
            def broken_append(directory, events):
                append(directory, events)
                if stage == 'append':
                    raise OSError('injected crash')
            ledger.put, ledger.append = broken_put, broken_append
            with self.assertRaises(OSError):
                ledger.emit({'event': 'provider.limit', 'native_run': 'worker', 'source_key': 'fault-request'})
            ledger.put, ledger.append = put, append
            self.assertTrue((ledger.directory / 'transaction.json').exists())
            ledger.replay()
            self.assertEqual(len(self.events(root)), 2)
            self.assertFalse((ledger.directory / 'transaction.json').exists())
            self.assertEqual(list((ledger.directory / 'pending').glob('*.json')), [])
        self.assertEqual(len(self.events(scope='machine')), 3)
        # An idle pause/stop remains incomplete evidence, not a fabricated turn.
        run = self.start()
        self.emit('turn.pause', 2000, native_run='worker-a')
        self.emit('turn.pause', 2100, native_run='worker-a')
        self.emit('turn.end', 3000, native_run='worker-a')
        reduced = t.reduce_runs(self.events(), 5000)[run]
        self.assertIsNone(reduced['active_sec'])
        self.assertIn('missing_turn_identity', reduced['coverage'])
        self.assertEqual(len([e for e in self.events() if e['event'] == 'turn.pause']), 1)

    def test_19_no_bytecode(self):
        repo = BIN.parents[6]
        for directory in (repo / 'plugins', repo / 'eval'):
            self.assertEqual(list(directory.rglob('__pycache__')), [])
            self.assertEqual(list(directory.rglob('*.pyc')), [])

    def counted(self, name):
        """t.<name> wrapped to count its calls, until the test ends."""
        real, calls = getattr(t, name), []
        setattr(t, name, lambda *a, **k: calls.append(a) or real(*a, **k))
        self.addCleanup(setattr, t, name, real)
        return calls

    def test_19b_the_ledger_is_not_parsed_again_for_every_event(self):
        self.start()
        scans = self.counted('scan')
        self.emit('turn.start', 2000, native_run='worker-a')
        self.emit('turn.end', 3000, native_run='worker-a')
        self.n -= 1  # the same event id again
        self.emit('turn.end', 3000, native_run='worker-a')
        self.assertEqual(scans, [])
        self.assertEqual([e['event'] for e in self.events()], ['run.start', 'turn.start', 'turn.end'])
        # a row something else wrote (an older helper): its id is learnt from the ledger, once
        ledger = self.ledger()
        path = ledger.directory / 'events.jsonl'
        other = json.loads(path.read_text().splitlines()[0])
        other['event_id'] = t.envelope({'event': 'telemetry.gap', 'event_id': 'written-elsewhere'}, 10000)['event']['event_id']
        with path.open('ab') as f:
            f.write(t.dump(other) + b'\n')
        del scans[:]
        for _ in range(2):
            ledger.emit({'event': 'telemetry.gap', 'event_id': 'written-elsewhere'})
        self.assertEqual(len(scans), 1)
        self.assertEqual(len(self.events()), 4)
        # and a ledger from before its size was kept
        state = json.loads((ledger.directory / 'bindings.json').read_text())
        del state['ledger_size'], state['processed_ids']
        ledger.put(ledger.directory / 'bindings.json', state)
        del scans[:]
        ledger.emit({'event': 'telemetry.gap', 'event_id': 'written-elsewhere'})
        self.assertEqual((len(scans), len(self.events())), (1, 4))

    def test_19c_a_torn_tail_longer_than_one_read(self):
        path = self.root / 'f'
        for whole in (b'', b'{"a":1}\n', b'x' * 70000 + b'\n'):
            for torn in (b'', b'y', b'z' * 65536, b'w' * 200000):
                path.write_bytes(whole + torn)
                fd = os.open(str(path), os.O_RDONLY)
                try:
                    self.assertEqual(t.torn_tail(fd), (len(whole), torn))
                finally:
                    os.close(fd)

    def test_19d_a_run_record_is_imported_once(self):
        runs = self.root / 'handoffs' / '.jarvis' / 'runs'
        runs.mkdir(parents=True)
        for n in range(3):
            (runs / ('term-%d' % n)).write_text('agent: codex\nbrief: handoffs/briefs/b%d.md\nspawned: %d\nstate: running\n' % (n, n + 1))
        self.assertEqual(self.ledger().sync_runs()['records'], 3)
        self.assertEqual(len(self.events()), 3)
        writes = self.counted('atomic')
        self.assertEqual(self.ledger().sync_runs()['records'], 3)
        self.assertEqual(writes, [])
        (runs / 'term-1').write_text('agent: codex\nbrief: handoffs/briefs/b1.md\nspawned: 2\nstate: merged\nended: 9\n')
        self.ledger().sync_runs()
        self.assertEqual([(e['event'], e['native_run']) for e in self.events()[3:]], [('run.end', 'term-1')])
        # what a timed-out hook left waiting is still picked up when no record is new
        self.ledger().spool(t.envelope({'event': 'telemetry.gap', 'event_id': 'left-waiting'}, 10000))
        self.ledger().sync_runs()
        self.assertEqual(len(self.events()), 5)
        self.assertEqual(list((self.ledger().directory / 'pending').iterdir()), [])

    def test_20_early_invocation_callbacks_and_expiry(self):
        run = self.start()
        early = self.emit('turn.start', 2000, run_id=run, generation='g1', invocation=1, turn_id='first')
        self.assertTrue(early['pending'])
        self.assertEqual(len(self.events()), 1)
        self.emit('invocation.start', 2000, run_id=run, generation='g1', invocation=1)
        self.assertEqual(self.events()[-1]['event'], 'turn.start')
        self.assertEqual(self.events()[-1]['generation'], 'g1')
        # An unseen generation, or a future invocation without a generation,
        # waits instead of being rejected as an already-known late callback.
        for kw in ({'generation': 'g2'}, {'invocation': 2}):
            self.assertTrue(self.emit('usage.observed', 3000, run_id=run, **kw)['pending'])
        self.emit('invocation.start', 3000, run_id=run, generation='g2', invocation=2)
        usage = [e for e in self.events() if e['event'] == 'usage.observed']
        self.assertEqual([(e['generation'], e['invocation']) for e in usage], [('g2', 2)] * 2)
        for kw, problem in (({'generation': 'g1', 'invocation': 3}, 'late_generation'),
                            ({'generation': 'unseen', 'invocation': 1}, 'late_invocation')):
            self.assertFalse(self.emit('usage.observed', 4000, run_id=run, **kw)['pending'])
            self.assertEqual(self.events()[-1]['source_key'], problem)
        self.assertTrue(self.emit('usage.observed', 5000, run_id=run, generation='g3', invocation=3)['pending'])
        self.ledger(304999).replay()
        self.assertTrue(list((self.ledger().directory / 'pending').glob('*.json')))
        self.ledger(305000).replay()
        self.assertEqual(self.events()[-1]['source_key'], 'unbound')
        self.assertIsNone(self.events()[-1]['run_id'])

    def test_21_same_ms_registration_order(self):
        ledger = self.ledger(2000)
        # Explicit names force callbacks ahead of registrations in directory order.
        for name, payload in (
            ('a', dict(event='turn.start', generation='g1', invocation=1, turn_id='turn')),
            ('b', dict(event='invocation.start', generation='g1', invocation=1)),
            ('c', dict(event='run.start', role='worker', agent='codex', source='registry', binding={'spawned_epoch': 2})),
        ):
            payload.update(native_run='worker', observed_at_ms=2000, event_id=name)
            ledger.put(ledger.directory / 'pending' / (name * 64 + '.json'), t.envelope(payload, 2000))
        ledger.replay()
        self.assertEqual([e['event'] for e in self.events()], ['run.start', 'invocation.start', 'turn.start'])
        self.assertEqual(list((ledger.directory / 'pending').glob('*.json')), [])

    def test_22_unfinished_turn_evidence_is_scoped(self):
        run = self.start()
        self.emit('turn.start', 2000, run_id=run, turn_id='early')
        self.emit('claude.activity', 3000, run_id=run, turn_id='early', activity={'kind': 'heartbeat', 'evidence_at_ms': 3000})
        for kind, at in (('start', 10000), ('pause', 11000), ('resume', 12000), ('end', 14000)):
            self.emit('turn.' + kind, at, run_id=run, turn_id='later')
        self.emit('claude.activity', 13000, run_id=run, turn_id='later', activity={'kind': 'heartbeat', 'evidence_at_ms': 13000})
        result = t.reduce_runs(self.events(), 20000)[run]
        self.assertEqual(result['working_intervals'], [[2000, 3000], [10000, 11000], [12000, 14000]])
        self.assertEqual(result['active_sec'], 4)
        self.emit('claude.activity', 4000, run_id=run, activity={'kind': 'heartbeat', 'evidence_at_ms': 4000})
        self.assertEqual(t.reduce_runs(self.events(), 20000)[run]['active_sec'], 5)

    def test_23_native_timestamps_and_unknown_duration(self):
        run = self.start()
        base = self.events()
        def reduce(extra):
            rows = [t.normalize(dict(event_id='native-%d' % i, run_id=run, invocation=1, turn_id='native', **e), 10000) for i, e in enumerate(extra)]
            return t.reduce_runs(base + rows, 20000)[run]
        orphan = reduce([dict(event='turn.end', observed_at_ms=3000)])
        self.assertIsNone(orphan['active_sec'])
        self.assertIsNone(orphan['hook_turn_sec'])
        self.assertIn('missing_turn_start', orphan['coverage'])
        regression = reduce([dict(event='turn.start', observed_at_ms=2000, started_at_ms=4000),
                             dict(event='turn.end', observed_at_ms=5000, ended_at_ms=3000)])
        self.assertIsNone(regression['active_sec'])
        self.assertIn('clock_regression', regression['coverage'])
        zero = reduce([dict(event='turn.end', observed_at_ms=2000), dict(event='turn.start', observed_at_ms=2000)])
        self.assertEqual(zero['active_sec'], 0.0)
        self.assertEqual(zero['working_intervals'], [[2000, 2000]])
        self.assertNotIn('clock_regression', zero['coverage'])
        reordered = reduce([dict(event='turn.end', observed_at_ms=2000, ended_at_ms=8000),
                            dict(event='turn.resume', observed_at_ms=5000),
                            dict(event='turn.pause', observed_at_ms=5000),
                            dict(event='turn.start', observed_at_ms=9000, started_at_ms=3000)])
        self.assertEqual(reordered['working_intervals'], [[3000, 8000]])
        self.assertEqual(reordered['active_sec'], 5)
        self.assertFalse({'clock_regression', 'missing_resume', 'missing_pause', 'missing_turn_start'} & set(reordered['coverage']))

    def test_24_invalid_mirror_files_and_empty_legacy_agent(self):
        self.emit('tap.observed')
        ledger = self.ledger()
        machine = t.ledger_path(self.root, 'machine', self.home)
        local = ledger.directory / 'mirror-pending'
        for directory in (local, machine / 'pending'):
            ledger.put(directory / 'a-corrupt.json', {})
            (directory / 'a-corrupt.json').write_bytes(b'{broken')
            ledger.put(directory / 'b-unredacted.json', t.normalize(dict(event='tap.observed', event_id=directory.name + '-bad', native_run='private-worker'), 10000))
            ledger.put(directory / ('c-valid-' + directory.name + '.json'), t.normalize(dict(event='tap.observed', event_id=directory.name + '-good'), 10000))
        private_machine = (machine / 'pending/b-unredacted.json').read_bytes()
        ledger.replay_mirror()
        self.assertIn('invalid_mirror_pending', ledger.warnings)
        self.assertNotIn('mirror_unavailable', ledger.warnings)
        self.assertEqual(len(self.events(scope='machine')), 3)
        for directory in (local, machine / 'pending'):
            self.assertEqual(sorted(p.name for p in directory.glob('*.json')), ['a-corrupt.json', 'b-unredacted.json'])
        # Local private input must never overwrite the distinct machine bad file.
        self.assertEqual((machine / 'pending/b-unredacted.json').read_bytes(), private_machine)
        records = self.root / 'handoffs/.jarvis/runs'
        records.mkdir(parents=True)
        (records / 'empty-agent').write_text('spawned: 1\nagent: \nstate: closed\nended: 2\n')
        result = ledger.sync_runs()
        self.assertEqual(result['records'], 1)
        self.assertNotIn('invalid_run_record', result['warnings'])
        rows = [e for e in self.events() if e['native_run'] == 'empty-agent']
        self.assertEqual([e['event'] for e in rows], ['run.start', 'run.end'])
        self.assertTrue(all(e['agent'] is None for e in rows))


    def test_25_mirror_episode_identity(self):
        for index in range(2):
            root = self.root / ('checkout-%d' % index)
            root.mkdir()
            ledger = self.ledger(root=root)
            ledger.emit(dict(event='run.start', native_run='worker-secret', agent='opencode', role='worker',
                             source='registry', generation='generation-secret', model='route/model',
                             binding={'spawned_epoch': 1}))
            ledger.emit(dict(event='provider.limit', native_run='worker-secret', turn_id='turn-secret',
                             limit={'kind': 'rate', 'episode_id': 'request-secret'}))
            local = self.events(root=root)[-1]
            mirrored = [e for e in self.events(scope='machine') if e['checkout_id'] == local['checkout_id']][-1]
            self.assertEqual(mirrored['invocation'], 1)
            for field in ('run_id', 'generation', 'turn_id'):
                self.assertEqual(mirrored[field], t.digest(local['checkout_id'], local[field]))
                bad = dict(mirrored, **{field: 'unhashed-secret'})
                with self.assertRaises(ValueError):
                    t.validate_mirror(bad)
            self.assertEqual(mirrored['limit']['episode_id'], t.digest(local['checkout_id'], 'request-secret'))
            for bad in (dict(mirrored, invocation='1'), dict(mirrored, invocation=True),
                        dict(mirrored, native_run='unhashed-secret'),
                        dict(mirrored, limit=dict(mirrored['limit'], episode_id='unhashed-secret'))):
                with self.assertRaises(ValueError):
                    t.validate_mirror(bad)
        mirrored = self.events(scope='machine')
        for field in ('run_id', 'generation', 'turn_id'):
            self.assertNotEqual(mirrored[0][field], mirrored[1][field])
        self.assertNotIn('secret', json.dumps(mirrored))

    def test_26_retry_after_boundary(self):
        from datetime import datetime, timezone
        from email.utils import format_datetime
        now = 1796640000000
        target = now + 90000
        dt = datetime.fromtimestamp(target / 1000, timezone.utc)
        cases = [(90, target), ('90', target), (1.5, now + 1500),
                 (target // 1000, target), (str(target), target),
                 (format_datetime(dt, usegmt=True), target), (dt.strftime('%a %b %d %H:%M:%S %Y'), target),
                 (dt.strftime('%A, %d-%b-%y %H:%M:%S GMT'), target), (dt.isoformat(), target),
                 (dt.isoformat().replace('+00:00', 'Z'), target),
                 (7 * 86400, now + 7 * 86400000),
                 (7 * 86400 + 1, None), (now - 1, None), (now // 1000, None),
                 (now + 7 * 86400000 + 1, None), ('1994-11-06T08:49:37Z', None),
                 ('Sun, 06 Nov 1994 08:49:37 GMT', None), ('SECRET-malformed-retry', None),
                 ('2026-12-07T00:00:00', None), ('', None), (True, None), ({'raw': 'SECRET-dict'}, None),
                 ([], None), (-1, None), (0, None), (None, None)]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(t.parse_retry_after(value, now), expected)
                self.emit('provider.limit', at=now, limit={'kind': 'rate'}, limit_input={'retry_after': value})
                e = self.events()[-1]
                self.assertEqual(e['limit']['retry_at_ms'], expected)
                self.assertEqual(e['quality'], 'incomplete' if value is not None and expected is None else 'observed')
        self.emit('provider.limit', at=now, limit={'kind': 'rate'})
        self.assertEqual((self.events()[-1]['limit']['retry_at_ms'], self.events()[-1]['quality']), (None, 'observed'))
        for key, value, expected in [('retry_after_ms', 90, now + 90), ('retryAfter', '90', target),
                                     ('reset_at', target // 1000, target), ('resets_at', target, target),
                                     ('reset_at', 90, None), ('retry_after_ms', 7 * 86400000 + 1, None)]:
            result = self.invoke('emit', dict(event='provider.limit', observed_at_ms=now,
                                 limit_input={key: value, 'request_id': 'native-request'}))
            e = next(e for e in self.events() if e['event_id'] == result['event_id'])
            self.assertEqual(e['limit']['retry_at_ms'], expected)
            self.assertEqual(e['limit']['episode_id'], 'native-request')
            self.assertEqual(e['quality'], 'observed' if expected else 'incomplete')
        # Raw invalid values cannot enter even a pending spool on local lock timeout.
        ledger = self.ledger(now=now, hook=True)
        with t.locked(ledger.directory, 0):
            ledger.emit(dict(event='provider.limit', limit_input={'retry_after': 'SECRET-spooled'}))
        for directory in (ledger.directory, t.ledger_path(self.root, 'machine', self.home)):
            for path in directory.rglob('*'):
                if path.is_file():
                    content = path.read_bytes()
                    self.assertNotIn(b'SECRET', content, path.name)
                    self.assertNotIn(b'limit_input', content, path.name)
        ledger.replay()

    def test_27_headless_failed_requests_and_recovery(self):
        spec = importlib.util.spec_from_file_location('headless_a3', BIN / 'jarvis-headless.py')
        h = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(h)
        st = h.new_stream('codex')
        self.start(generation='headless-generation', model='old-model')
        count = 0
        for request in ('request-one', 'request-two', 'request-one', None, None):
            rec = {'type': 'error', 'message': 'RESOURCE_EXHAUSTED SECRET-headless',
                   'request_id': request, 'retry_after_ms': 120000}
            acts = h.normalize_codex(rec, st)
            payload, = [p for kind, p in acts if kind == 'tm']
            self.assertEqual(payload['limit']['retry_at_ms'] - payload['observed_at_ms'], 120000)
            self.ledger().emit(dict(payload, native_run='worker-a', source='headless', agent='codex'))
            count += 1
        limits = [e for e in self.events(scope='machine') if e['event'] == 'provider.limit']
        self.assertEqual(len(limits), count)
        self.assertEqual(len({e['event_id'] for e in limits}), 5)
        ids = [e['limit']['episode_id'] for e in limits]
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(ids[0], ids[2])
        self.assertEqual(ids[3:], [None, None])
        self.assertNotIn('SECRET', json.dumps(self.events()))
        # Each native error shape reaches the same normalizer, without raw text.
        errors = {
            'claude': {'type': 'assistant', 'error': 'rate_limit', 'request_id': 'c',
                       'headers': {'retry-after': 'bad SECRET'}, 'message': {}},
            'codex': {'type': 'turn.failed', 'error': {'statusCode': 429, 'requestId': 'x', 'retryAfter': 30}},
            'opencode': {'type': 'error', 'error': {'data': {'statusCode': 429, 'requestID': 'o', 'retry_after': 45}}},
            'agy': {'type': 'result', 'result': {'error': {'statusCode': 429, 'id': 'a', 'retry_after_ms': 60000}}},
        }
        for agent, rec in errors.items():
            actions = h.NORMALIZERS[agent](rec, h.new_stream(agent))
            payload, = [p for k, p in actions if k == 'tm' and p.get('event') == 'provider.limit']
            self.assertIsNotNone(payload['limit']['episode_id'])
            if agent == 'claude':
                self.assertEqual(payload['quality'], 'incomplete')
                self.assertIsNone(payload['limit']['retry_at_ms'])
            else:
                self.assertGreater(payload['limit']['retry_at_ms'], payload['observed_at_ms'])
            self.assertNotIn('SECRET', json.dumps(payload))
        for agent, rec in [
            ('claude', {'type': 'result', 'subtype': 'success', 'model': 'answer', 'provider': 'route-b'}),
            ('codex', {'type': 'turn.completed', 'model': 'answer', 'provider': 'route-b'}),
            ('agy', {'type': 'result', 'result': {'status': 'success', 'modelName': 'answer', 'provider': 'route-b'}}),
        ]:
            st = h.new_stream(agent)
            h.tm_model(st, 'old', 'route-a')
            actions = h.NORMALIZERS[agent](rec, st)
            events = [p for k, p in actions if k == 'tm' and p.get('event') in ('model.observed', 'provider.recovered')]
            self.assertEqual([p['event'] for p in events], ['model.observed', 'provider.recovered'])
            self.assertTrue(all((p['model'], p['provider']) == ('answer', 'route-b') for p in events))


TPL = BIN.parents[1]
PAYLOADS = BIN.parents[6] / 'eval' / 'hook-payloads'
# A caller's worker, lead or host environment would change what bin/jarvis does under test.
SCRUB = ('JARVIS_AGENT JARVIS_ROLE JARVIS_RUN JARVIS_BRIEF JARVIS_MODEL JARVIS_EFFORT JARVIS_PROMPT JARVIS_GENERATION '
         'JARVIS_LOCK_DIR JARVIS_HEADLESS_EVENTS JARVIS_HEADLESS_INVOCATION JARVIS_HEADLESS_GENERATION JARVIS_HEADLESS_JOB '
         'JARVIS_HOST JARVIS_OPEN JARVIS_OWNER JARVIS_LEAD_AGENT JARVIS_LEAD_LAUNCHED_AGENT JARVIS_SPAWN_LEASE '
         'JARVIS_SPAWN_RAN JARVIS_VERIFY_CONTEXT JARVIS_STATUSLINE_CMD JARVIS_PUSH SUPERSET_TERMINAL_ID '
         'SUPERSET_WORKSPACE_ID ULTRON_SESSION_ID TMUX TMUX_PANE REX_BLOCK REX_BIN CLAUDECODE CLAUDE_CODE_SESSION_ID '
         'CLAUDE_CODE_ENTRYPOINT CLAUDE_PROJECT_DIR ANTIGRAVITY_AGENT OPENCODE OPENCODE_CONFIG_CONTENT CODEX_THREAD_ID '
         'CODEX_SHELL TYPESAFE_API_KEY').split()
# One stand-in for every CLI a producer may start: it records its argv and Jarvis environment,
# answers tmux, rex and superset as a host would, and plays an agent's stream from
# $TM_FAKE/<agent>.<headless invocation>.jsonl ({SID}: the session it was handed).
FAKE = r'''
import json, os, sys
name, args, d = sys.argv[1], sys.argv[2:], os.environ.get("TM_FAKE")
if not d:
    sys.exit(97)
env = {k: v for k, v in os.environ.items() if k.startswith("JARVIS_") or k in ("TMUX_PANE", "REX_BLOCK", "SUPERSET_TERMINAL_ID")}
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"as": name, "argv": args, "env": env}) + "\n")
if name == "tmux":
    print({"display-message": "$1", "new-window": "%42"}.get(args[0], "") if args else "")
elif name == "rex":
    if args[:2] == ["window", "new"]:
        print(json.dumps({"block_ids": ["block:rexblk1"]}))
elif name == "superset":
    if args[:2] == ["terminals", "create"]:
        print(json.dumps({"terminalId": "term-s1"}))
elif name == "tail":
    sys.exit(0)
else:
    sid = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("--session-id", "--resume")), "")
    base = os.path.join(d, "%s.%s" % (name, os.environ.get("JARVIS_HEADLESS_INVOCATION", "0")))
    try:
        sys.stdout.write(open(base + ".jsonl").read().replace("{SID}", sid))
    except OSError:
        pass
    sys.stdout.flush()
    try:
        sys.exit(int(open(base + ".rc").read()))
    except (OSError, ValueError):
        sys.exit(0)
'''
HOST = r'''# a host for the producer tests: no terminals; close fails while FAKE_CLOSE_FAIL is set
fake_self() { printf '%s' "${FAKE_SELF:-}"; }
fake_spawn() { echo fake-1; }
fake_run() { :; }
fake_list() { return 0; }
fake_read() { :; }
fake_send() { :; }
fake_close() { [ -z "${FAKE_CLOSE_FAIL:-}" ] || { echo "fake close refused" >&2; return 1; }; }
'''
# Drives a builtin-ESM plugin with node: child_process.spawn is wrapped so each step waits
# for every hook it started, then the steps (chat.message or event) are fed in order.
NODE = r'''
import { createRequire, syncBuiltinESMExports } from "node:module";
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";
const require = createRequire(import.meta.url);
const cp = require("node:child_process");
const real = cp.spawn, pending = new Set();
cp.spawn = (...a) => {
  const c = real(...a);
  const p = new Promise((done) => { c.on("close", done); c.on("error", done); });
  pending.add(p);
  p.then(() => pending.delete(p));
  return c;
};
syncBuiltinESMExports();
const [plugin, name, file] = process.argv.slice(2);
const hooks = await (await import(pathToFileURL(plugin).href))[name]({});
for (const step of JSON.parse(readFileSync(file, "utf8"))) {
  if (step.hook) await hooks[step.hook](step.input, step.output);
  else await hooks.event({ event: step });
  while (pending.size) await Promise.all([...pending]);
}
'''


class Producers(unittest.TestCase):
    """Each producer of A2, run for real against a throwaway checkout and JARVIS_HOME."""

    def setUp(self):
        self.root = TMP / ('p-' + self._testMethodName)
        self.root.mkdir()
        self.home, self.jh, self.bin, self.fake = (self.root / n for n in ('home', 'jh', 'bin', 'fake'))
        for d in (self.home, self.jh, self.bin, self.fake):
            d.mkdir()
        (self.root / 'fake.py').write_text(FAKE)
        # python3 is this interpreter, so the stock-Python run drives the bash adapters too;
        # bash is the one under test (handoffs/bin/jarvis is #!/usr/bin/env bash)
        for name, line in [('python3', 'exec %s "$@"' % self.q(sys.executable)), ('bash', 'exec %s "$@"' % self.q(BASH))] + \
                [(n, 'exec %s -I -B %s %s "$@"' % (self.q(sys.executable), self.q(self.root / 'fake.py'), n))
                 for n in ('claude', 'codex', 'opencode', 'agy', 'tmux', 'rex', 'superset')]:
            (self.bin / name).write_text('#!/bin/sh\n%s\n' % line)
            (self.bin / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in SCRUB}
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ['PATH'], HOME=str(self.home), JARVIS_HOME=str(self.jh),
                        TM_FAKE=str(self.fake), JARVIS_MODELS_REFRESH_H='0', GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='telemetrytest', GIT_AUTHOR_EMAIL='telemetrytest@example.invalid',
                        GIT_COMMITTER_NAME='telemetrytest', GIT_COMMITTER_EMAIL='telemetrytest@example.invalid')
        self.repos = []

    def tearDown(self):
        for r in self.repos:  # headless supervisors this test started, by the helper's own close
            for d in (r / 'handoffs/.jarvis/headless').glob('hl-*'):
                subprocess.run([sys.executable, '-I', '-B', str(r / 'handoffs/bin/jarvis-headless.py'), 'close', '--root', str(r),
                                '--run', d.name, '--grace', '1', '--reap', '1'], env=self.env, capture_output=True, timeout=60)

    @staticmethod
    def q(p):
        return "'%s'" % str(p).replace("'", "'\\''")

    def repo(self, name='r', conf=(), ignore='handoffs/.jarvis/\n'):
        """A checkout as jarvis:setup leaves it, plus a fake host and a driver that runs one bin/jarvis function."""
        r = self.root / name
        r.mkdir()
        shutil.copytree(str(TPL / 'handoffs'), str(r / 'handoffs'), symlinks=True)
        shutil.copyfile(str(TPL / 'AGENTS.md'), str(r / 'AGENTS.md'))
        text = (TPL / 'handoffs/jarvis.conf').read_text()
        for k, v in (('{{MAX_CLAUDE}}', '50'), ('{{AMBER}}', '50'), ('{{RED}}', '75')):
            text = text.replace(k, v)
        text += 'JARVIS_MAX_CLAUDE_GLOBAL=50 JARVIS_MAX_OPUS=50 JARVIS_AMBER_GLOBAL=50 JARVIS_AMBER_OPUS=50\n'
        text += 'JARVIS_BATCH_SEC=0 JARVIS_PUSH=0 JARVIS_STOP_GRACE=0\n' + ''.join(l + '\n' for l in conf)
        (r / 'handoffs/jarvis.conf').write_text(text)
        (r / 'handoffs/bin/hosts').mkdir()
        (r / 'handoffs/bin/hosts/fake.sh').write_text(HOST)
        src = (BIN / 'jarvis').read_text()
        (r / 'handoffs/bin/jarvis-drv').write_text(src[:src.index('\ncmd="${1:-}"\n')] +
            '\n[ -z "${TM_NOPERL:-}" ] || have() { [ "$1" != perl ] && command -v "$1" >/dev/null 2>&1; }\n"$@"\n')
        (r / '.gitignore').write_text(ignore)
        (r / 'handoffs/briefs/task.md').write_text('# task\nworker: codex\n\n## Goal\nA fixture.\n')
        self.git(r, 'init', '-q')
        self.git(r, 'add', '-A')
        self.git(r, 'commit', '-qm', 'init')
        self.repos.append(r)
        return r

    def git(self, r, *args):
        p = subprocess.run(['git'] + list(args), cwd=str(r), env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def run_(self, r, argv, stdin='', env=None, code=0, timeout=120):
        e = dict(self.env)
        for k, v in (env or {}).items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        p = subprocess.run(argv, cwd=str(r), env=e, input=stdin, text=True, capture_output=True, timeout=timeout)
        if code is not None:
            self.assertEqual(p.returncode, code, '%s: %s%s' % (argv, p.stdout, p.stderr))
        return p

    def j(self, r, *args, **kw):
        return self.run_(r, [BASH, 'handoffs/bin/jarvis'] + list(args), **kw)

    def drv(self, r, *args, **kw):
        return self.run_(r, [BASH, 'handoffs/bin/jarvis-drv'] + list(args), **kw)

    def hook(self, r, kind, payload=None, env=None, **kw):
        stdin = payload if isinstance(payload, str) else json.dumps(payload) if payload is not None else ''
        return self.j(r, 'hook', 'event', kind, stdin=stdin, env=env, **kw)

    def lead(self, r, kind, agent, gen, payload=None, env=None):
        return self.j(r, 'hook', 'lead', kind, agent, gen, stdin=json.dumps(payload or {}), env=env)

    def payload(self, name, **change):
        p = json.loads((PAYLOADS / name).read_text())
        p.update(change)
        return p

    def record(self, r, run, agent, spawned, brief='handoffs/briefs/task.md', **kw):
        """A worker's run record as spawn writes it (lib/runs.sh's run_set: its registry run.start)."""
        kv = ['run', run, 'brief', brief, 'agent', agent, 'model', kw.pop('model', 'default'), 'host', kw.pop('host', 'tmux'),
              'spawned', str(spawned), 'state', 'running']
        for k, v in kw.items():
            kv += [k, v]
        self.drv(r, 'run_set', run, *kv)

    def events(self, r, scope='local'):
        got = t.read_events(r, scope, self.jh)
        self.assertTrue(got['ok'], got)
        return got['events']

    def of(self, r, run=None, native=None, kinds=None):
        return [e for e in self.events(r) if (run is None or e['run_id'] == run) and (native is None or e['native_run'] == native)
                and (kinds is None or e['event'] in kinds)]

    def runs(self, r, **match):
        return [e['run_id'] for e in self.events(r) if e['event'] == 'run.start' and all(e[k] == v for k, v in match.items())]

    def clean(self, r, secrets=(), gaps=()):
        """Both ledgers whole, nothing pending, only the expected gaps, and no secret anywhere in them."""
        for scope in ('local', 'machine'):
            got = t.read_events(r, scope, self.jh)
            c = got['coverage']
            self.assertTrue(got['ok'], (scope, got['errors']))
            for k in ('malformed', 'unsupported', 'pending', 'mirror_pending', 'quarantined', 'truncated_bytes'):
                self.assertEqual(c.get(k, 0), 0, (scope, k, c))
            self.assertNotIn('transaction_pending', c['warnings'])
            self.assertEqual(sorted(e['source_key'] for e in got['events'] if e['event'] == 'telemetry.gap'), sorted(gaps), scope)
        for d in (t.ledger_path(r, 'local'), t.ledger_path(r, 'machine', self.jh)):
            for p in (d.rglob('*') if d.exists() else []):
                if p.is_file():
                    data = p.read_bytes().decode('utf-8', 'replace')
                    for s in secrets:
                        self.assertNotIn(s, data, p)
        machine = json.dumps(self.events(r, 'machine'))
        for s in (str(r), str(self.root)):
            self.assertNotIn(s, machine)

    def now_ms(self):
        return int(time.time() * 1000) + 5000

    def test_01_run_registry_lifecycle(self):
        r = self.repo(conf=['JARVIS_HOST=fake'])
        sp = int(time.time()) - 600
        # bash run_set, with its perl lock and without perl: the record as before, its status, one start and end
        for run, noperl, model, state, why, outcome in (
                ('w-perl', '', 'gpt-5.6-sol', 'merged', 'merged abc', 'merged'),
                ('w-noperl', '1', 'default', 'closed', 'spawn failed: recording the run failed', 'failed'),
                ('w-lost', '', 'default', 'lost', 'gone', 'lost')):
            env = {'TM_NOPERL': noperl}
            p = self.drv(r, 'run_set', run, 'run', run, 'brief', 'handoffs/briefs/task.md', 'agent', 'codex', 'model', model,
                         'host', 'tmux', 'spawned', str(sp), 'state', 'running', env=env)
            self.assertEqual(p.stdout, '')
            self.assertEqual(bool(p.stderr), bool(noperl))  # only the no-lock warning
            self.drv(r, 'run_set', run, 'note', 'kept', env=env)
            self.drv(r, 'run_set', run, 'state', state, 'ended', str(sp + 30), 'reason', why, env=env)
            self.assertEqual((r / 'handoffs/.jarvis/runs' / run).read_text(),
                             'run: %s\nbrief: handoffs/briefs/task.md\nagent: codex\nmodel: %s\nhost: tmux\nspawned: %d\nstate: %s\n'
                             'note: kept\nended: %d\nreason: %s\n' % (run, model, sp, state, sp + 30, why))
            rows = self.of(r, native=run)
            self.assertEqual([e['event'] for e in rows], ['run.start', 'run.end'])
            start, end = rows
            self.assertEqual((start['source'], start['role'], start['agent'], start['brief'], start['invocation'], start['observed_at_ms']),
                             ('registry', 'worker', 'codex', 'handoffs/briefs/task.md', 1, sp * 1000))
            self.assertEqual((start['model'], start['model_source']), ('gpt-5.6-sol', 'launch') if model != 'default' else (None, 'unknown'))
            self.assertEqual((end['outcome'], end['ended_at_ms'], end['run_id']), (outcome, (sp + 30) * 1000, start['run_id']))
        # the caller's status, exactly: a failed write's, and 0 whatever telemetry does
        runs = r / 'handoffs/.jarvis/runs'
        runs.chmod(0o500)
        try:
            want = self.drv(r, 'run_write', 'w-perl', '0', '', '', 'state', 'x', code=None).returncode
            got = self.drv(r, 'run_set', 'w-perl', 'state', 'closed', code=None).returncode
        finally:
            runs.chmod(0o700)
        self.assertNotEqual(want, 0)
        self.assertEqual(got, want)
        broken = self.root / 'broken'
        broken.mkdir()
        (broken / 'python3').write_text('#!/bin/sh\necho out; echo err >&2; exit 7\n')
        (broken / 'python3').chmod(0o755)
        p = self.drv(r, 'run_set', 'w-broken', 'spawned', str(sp), 'state', 'running', env={'PATH': str(broken) + os.pathsep + self.env['PATH']})
        self.assertEqual((p.stdout, p.stderr), ('', ''))
        self.assertTrue((runs / 'w-broken').exists())
        self.assertEqual(self.of(r, native='w-broken'), [])
        # the Python core's _run-set and close: the same ids as bash, so each fact is one event
        self.record(r, 'w-both', 'claude', sp, host='fake')
        self.j(r, '_run-set', 'w-both', 'state', 'running')
        self.assertEqual(self.j(r, '_run-set', 'w-none', 'state', 'running', code=4).stdout, '')
        self.j(r, 'close', 'w-both')
        self.drv(r, 'run_set', 'w-both', 'state', 'closed')
        self.j(r, '_run-set', 'w-both', 'state', 'closed')
        rows = self.of(r, native='w-both')
        self.assertEqual([(e['event'], e['outcome']) for e in rows], [('run.start', None), ('run.end', 'closed')])
        ended = int((runs / 'w-both').read_text().split('ended: ')[1].split('\n')[0])
        self.assertEqual(rows[1]['observed_at_ms'], ended * 1000)
        self.j(r, '_run-set', 'w-core', 'state', 'running', code=4)
        self.drv(r, 'run_set', 'w-core', 'run', 'w-core', 'agent', 'agy', 'spawned', str(sp))  # no state: still a start
        self.j(r, '_run-set', 'w-core', 'state', 'lost', 'ended', str(sp + 5))
        self.assertEqual([(e['event'], e['outcome']) for e in self.of(r, native='w-core')], [('run.start', None), ('run.end', 'lost')])
        reduced = t.reduce_runs(self.events(r), self.now_ms())
        self.assertEqual(len(reduced), 5)
        self.assertTrue(all(not x['open'] for x in reduced.values()))
        self.assertTrue(all('telemetry_gap' not in x['coverage'] for x in reduced.values()))
        self.clean(r)

    def evfile(self, r, brief='task'):
        try:
            lines = (r / 'handoffs/.jarvis/events' / (brief + '.jsonl')).read_text().splitlines()
        except OSError:
            return []
        return [(x['kind'], x['run']) for x in map(json.loads, lines)]

    def test_02_worker_turn_hooks(self):
        r = self.repo()
        sp = int(time.time()) - 1
        me = {'JARVIS_ROLE': 'worker', 'JARVIS_BRIEF': 'handoffs/briefs/task.md', 'JARVIS_RUN': '%7', 'JARVIS_GENERATION': 'g-7'}
        self.record(r, '%7', 'claude', sp)
        secret = 'SECRET-answer-text'
        ups = self.payload('user-prompt-submit.json', prompt='SECRET-prompt-text')
        second = '00000000-0000-4000-8000-000000000002'
        for kind, payload in (('launch', None), ('working', ups), ('stop', self.payload('stop.json', last_assistant_message=secret)),
                              ('notification', {'session_id': 's', 'notification_type': 'idle_prompt'}),
                              ('working', dict(ups, prompt_id=second)),
                              ('notification', {'session_id': 's', 'notification_type': 'permission_prompt'}),
                              ('stop', self.payload('stop.json', prompt_id=second)),
                              ('ended', self.payload('session-end.json', reason='other', prompt_id=second)),
                              ('limit', {'status_code': 429, 'code': 'RATE_LIMITED', 'kind': 'rate'})):
            p = self.hook(r, kind, payload, env=me)
            self.assertEqual((p.stdout, p.stderr), ('', ''))
        # the events file exactly as before: launch and limit write no line, idle_prompt is a wait
        self.assertEqual(self.evfile(r), [(k, '%7') for k in ('working', 'stop', 'waiting', 'working', 'permission', 'stop', 'ended')])
        run = self.runs(r, native_run='%7')[0]
        rows = self.of(r, run)
        self.assertEqual([e['event'] for e in rows], [
            'run.start', 'invocation.start', 'turn.start', 'claude.activity', 'turn.end', 'claude.activity',
            'turn.start', 'claude.activity', 'turn.pause', 'turn.end', 'claude.activity', 'provider.limit'])
        self.assertEqual({(e['generation'], e['invocation']) for e in rows[1:]}, {('g-7', 1)})
        self.assertEqual([e['activity']['kind'] for e in rows if e['activity']], ['request', 'completion'] * 2)
        self.assertEqual(rows[-1]['limit'], dict(dict.fromkeys(t.SUBFIELDS['limit']), kind='rate', code='RATE_LIMITED', status_code=429,
                                                 evidence='structured'))
        self.assertTrue(all(e['source'] == 'hook' for e in rows[1:]))
        # a worker's /clear: a new session, the same run, no gap
        for kind, sid in (('working', 'after-clear'), ('stop', 'after-clear')):
            self.hook(r, kind, {'session_id': sid}, env=me)
        self.assertEqual(len(self.of(r, run, kinds=('turn.start',))), 3)
        self.assertEqual(len(self.of(r, run, kinds=('turn.end',))), 3)
        # early hooks, before spawn records the run: they wait, then bind to its registry start
        early = dict(me, JARVIS_RUN='%8', JARVIS_GENERATION='g-8', JARVIS_AGENT='codex')
        sp8 = int(time.time())
        self.hook(r, 'launch', env=early)
        self.hook(r, 'working', self.payload('codex-user-prompt-submit.json'), env=early)
        self.assertEqual(self.of(r, native='%8'), [])
        self.assertEqual(t.read_events(r, 'local', self.jh)['coverage']['pending'], 3)
        self.record(r, '%8', 'codex', sp8)
        rows = self.of(r, native='%8')
        # one hook's events share a millisecond: their replay order is not defined
        self.assertEqual([e['event'] for e in rows[:2]] + sorted(e['event'] for e in rows[2:]),
                         ['run.start', 'invocation.start', 'model.observed', 'turn.start'])
        self.assertEqual({e['run_id'] for e in rows}, {self.runs(r, native_run='%8')[0]})
        turn, = [e for e in rows if e['event'] == 'turn.start']
        model, = [e for e in rows if e['event'] == 'model.observed']
        self.assertEqual((turn['generation'], turn['turn_id'], model['model']), ('g-8', '00000000-0000-4000-8000-000000000001', 'gpt-5.6-terra'))
        # agy: a structured 429 is a limit with an allowlisted code (its text never stored); a clean stop recovers
        agy = dict(me, JARVIS_RUN='%9', JARVIS_GENERATION='g-9')
        self.record(r, '%9', 'agy', sp)
        quota = 'RESOURCE_EXHAUSTED (code 429): SECRET-agy-quota-text'
        # (its PreInvocation hook runs jarvis with no stdin: the model comes with the stop)
        for kind, payload in (('launch', None), ('working', None), ('stop', self.payload('agy-stop.json', error=quota)),
                              ('working', None), ('stop', self.payload('agy-stop.json'))):
            self.hook(r, kind, payload, env=agy)
        rows = [e for e in self.of(r, native='%9') if e['event'] != 'run.start']
        self.assertEqual([e['event'] for e in rows], ['invocation.start', 'turn.start', 'turn.end', 'model.observed', 'provider.limit',
                                                     'turn.start', 'turn.end', 'model.observed', 'provider.recovered'])
        self.assertEqual((rows[4]['limit']['kind'], rows[4]['limit']['code'], rows[4]['limit']['status_code'], rows[4]['limit']['evidence']),
                         ('quota', 'RESOURCE_EXHAUSTED', 429, 'structured'))
        self.assertEqual(rows[3]['model'], 'gemini-4-neon-low')
        # a headless worker's hooks are its supervisor's: nothing at all here
        before, lines = len(self.events(r)), self.evfile(r)
        for kind in ('launch', 'working', 'stop'):
            self.hook(r, kind, ups, env=dict(me, JARVIS_HEADLESS_EVENTS='1'))
        self.assertEqual((len(self.events(r)), self.evfile(r)), (before, lines))
        for x in t.reduce_runs(self.events(r), self.now_ms()).values():
            self.assertTrue(x['open'])
            self.assertNotIn('telemetry_gap', x['coverage'])
        self.clean(r, secrets=(secret, 'SECRET-prompt-text', 'SECRET-agy-quota-text'))

    def claim(self, r, terminal):
        """OPEN.md names Jarvis's terminal, as jarvis start leaves it."""
        p = r / 'handoffs/OPEN.md'
        p.write_text(''.join('Jarvis session: %s · claude/opus\n' % terminal if l.startswith('Jarvis session:') else l
                             for l in p.read_text().splitlines(True)))

    def transcript(self, r, name, idle_min=0, tokens=0):
        p = r / name
        line = '' if not tokens else json.dumps({'type': 'assistant', 'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - idle_min * 60)),
                                                 'message': {'model': 'claude-opus-5-5', 'usage': {'input_tokens': tokens}}}) + '\n'
        p.write_text(line)
        return str(p)

    def test_03_claude_lead_and_worker_prompts(self):
        r = self.repo(conf=['JARVIS_HOST=fake'])
        self.claim(r, 'lead-t')
        tp = self.transcript(r, 't.jsonl')
        lead = {'FAKE_SELF': 'lead-t'}
        def prompt(sid, pid, text='SECRET-lead-prompt', path=tp, env=lead):
            return self.j(r, 'hook', 'prompt', stdin=json.dumps({'session_id': sid, 'transcript_path': path, 'prompt': text, 'prompt_id': pid}), env=env)
        self.assertEqual(prompt('S1', 'p1').stdout, '')
        self.hook(r, 'stop', {'session_id': 'S1', 'prompt_id': 'p1', 'last_assistant_message': 'SECRET-lead-answer'})
        prompt('S1', 'p2')
        for kind, payload in (('notification', {'session_id': 'S1', 'notification_type': 'idle_prompt'}),
                              ('notification', {'session_id': 'S1', 'notification_type': 'permission_prompt'}),
                              ('stop', {'session_id': 'S1', 'prompt_id': 'p2'}), ('ended', {'session_id': 'S1', 'prompt_id': 'p2', 'reason': 'logout'}),
                              ('stop', {'session_id': 'S2', 'prompt_id': 'p9'}), ('working', {'session_id': 'S1', 'prompt_id': 'p9'})):
            p = self.hook(r, kind, payload)
            self.assertEqual((p.stdout, p.stderr), ('', ''))
        prompt('S1', 'p3', '/clear')  # a slash command: session.json, no telemetry
        self.assertEqual(json.loads((r / 'handoffs/.jarvis/session.json').read_text())['session_id'], 'S1')
        leads = self.runs(r, role='lead')
        self.assertEqual(len(leads), 1)
        rows = self.of(r, leads[0])
        self.assertEqual([(e['event'], e['turn_id'], (e['activity'] or {}).get('kind')) for e in rows], [
            ('run.start', None, None), ('claude.activity', None, 'prompt'), ('turn.start', 'p1', None),
            ('turn.end', 'p1', None), ('claude.activity', None, 'completion'),
            ('claude.activity', None, 'prompt'), ('turn.start', 'p2', None), ('turn.pause', 'p2', None),
            ('turn.end', 'p2', None), ('claude.activity', None, 'completion')])
        self.assertEqual((rows[0]['agent'], rows[0]['source'], rows[0]['session_key']), ('claude', 'hook', t.digest('claude', 'S1')))
        self.assertTrue(all(e['session_key'] == rows[0]['session_key'] for e in rows))
        # the idle guard stops a prompt: its activity counts, its turn never starts
        before = len(rows)
        out = prompt('S1', 'p4', path=self.transcript(r, 'old.jsonl', idle_min=120, tokens=400000)).stdout
        self.assertEqual(json.loads(out)['decision'], 'block')
        self.assertEqual([e['event'] for e in self.of(r, leads[0])[before:]], ['claude.activity'])
        # a Claude worker's prompt: its run's activity, across its /clear, never a lead
        self.record(r, '%3', 'claude', int(time.time()) - 5)
        me = {'JARVIS_ROLE': 'worker', 'JARVIS_RUN': '%3', 'JARVIS_GENERATION': 'g-3', 'JARVIS_BRIEF': 'handoffs/briefs/task.md'}
        self.hook(r, 'launch', env=me)
        for sid in ('w1', 'w2'):
            prompt(sid, 'wp', env=me)
        worker = self.runs(r, native_run='%3')[0]
        self.assertEqual([(e['event'], e['activity']['kind'] if e['activity'] else None, e['generation']) for e in self.of(r, worker)],
                         [('run.start', None, None), ('invocation.start', None, 'g-3'), ('claude.activity', 'prompt', 'g-3'),
                          ('claude.activity', 'prompt', 'g-3')])
        self.assertEqual(self.runs(r, role='lead'), leads)
        self.assertEqual(json.loads((r / 'handoffs/.jarvis/session.json').read_text())['session_id'], 'S1')
        # an external lead: only its bound session's prompts and stops
        x = self.repo('ext', conf=['JARVIS_HOST=fake'])
        self.claim(x, 'external')
        (x / 'handoffs/.jarvis').mkdir(exist_ok=True)
        (x / 'handoffs/.jarvis/lead.external.json').write_text('{"session_id": "SX"}\n')
        tpx = self.transcript(x, 't.jsonl')
        for sid in ('SY', 'SX'):
            self.j(x, 'hook', 'prompt', stdin=json.dumps({'session_id': sid, 'transcript_path': tpx, 'prompt': 'go', 'prompt_id': 'x1'}))
            self.hook(x, 'stop', {'session_id': sid, 'prompt_id': 'x1'})
        rows = self.events(x)
        self.assertEqual([e['event'] for e in rows], ['run.start', 'claude.activity', 'turn.start', 'turn.end', 'claude.activity'])
        self.assertEqual({(e['role'], e['session_key']) for e in rows}, {('lead', t.digest('claude', 'SX'))})
        for repo in (r, x):
            self.clean(repo, secrets=('SECRET-lead-prompt', 'SECRET-lead-answer'))

    def test_03b_team_mode_named_in_a_conf(self):
        r = self.repo(conf=['JARVIS_HOST=fake'])
        (r / 'handoffs/jarvis.local.conf').write_text('JARVIS_OWNER=ana\n')
        self.claim(r, 'lead-t')
        (r / 'handoffs/OPEN.md').rename(r / 'handoffs/OPEN.ana.md')
        self.j(r, 'hook', 'prompt', env={'FAKE_SELF': 'lead-t'}, stdin=json.dumps(
            {'session_id': 'S1', 'transcript_path': self.transcript(r, 't.jsonl'), 'prompt': 'go', 'prompt_id': 'p1'}))
        self.hook(r, 'stop', {'session_id': 'S1', 'prompt_id': 'p1'})
        self.assertIn('turn.end', [e['event'] for e in self.events(r)])

    def launched(self, r, agent, gen):
        """What jarvis lead records before its launch script runs (cmd_lead)."""
        (r / 'handoffs/.jarvis').mkdir(exist_ok=True)
        (r / 'handoffs/.jarvis/lead.launch').write_text('agent: %s\nterminal: lead-t\ngeneration: %s\n' % (agent, gen))

    def test_04_lead_launch_and_hooks(self):
        r = self.repo(conf=['JARVIS_HOST=fake'])
        shutil.copytree(str(BIN.parents[3] / 'run'), str(r / 'handoffs/skills/jarvis-run'))
        conf = (r / 'handoffs/jarvis.conf').read_text()
        jarvis = self.q(r / 'handoffs/bin/jarvis')
        # each lead's launch script registers it before its CLI: this JARVIS_HOME, its own generation
        for agent, extra in (('agy', ''), ('codex', ''), ('opencode', 'JARVIS_LEAD_MODEL=prov/lead-m\n')):
            (r / 'handoffs/jarvis.conf').write_text(conf + 'JARVIS_LEAD_AGENT=%s\n%s' % (agent, extra))
            self.j(r, 'lead', '--print')
            lines = (r / 'handoffs/.jarvis/launch/lead/preview/lead.sh').read_text().splitlines()
            home, launch = 'export JARVIS_HOME=%s' % self.q(self.jh), '%s hook lead launch %s preview </dev/null' % (jarvis, agent)
            self.assertEqual(lines.count(home), 1, lines)
            self.assertEqual(lines.count(launch), 1, lines)
            self.assertLess(lines.index(home), lines.index(launch))
            self.assertTrue(lines[-1].startswith(agent + ' '), lines[-1])
            self.assertFalse(any(l.startswith(agent + ' ') or l.startswith('command ') for l in lines[:lines.index(launch)]))
        # codex: the launch lines themselves register the verified lead
        (r / 'handoffs/jarvis.conf').write_text(conf + 'JARVIS_LEAD_AGENT=codex\n')
        self.launched(r, 'codex', 'preview')
        self.run_(r, ['sh', '-c', '%s\n%s hook lead launch codex preview </dev/null' % (home, jarvis)],
                  env={'JARVIS_MODEL': 'gpt-6-astra'})
        lead = self.runs(r, role='lead')
        self.assertEqual(len(lead), 1)
        start = self.events(r)[0]
        self.assertEqual((start['agent'], start['source'], start['model'], start['model_source'], start['generation']),
                         ('codex', 'registry', 'gpt-6-astra', 'launch', 'preview'))
        prefix = 'You are Jarvis, on codex (JARVIS_LEAD_AGENT=codex) SECRET-codex-prompt'
        g = 'preview'
        steps = [('working', {'session_id': 'R1', 'prompt': prefix, 'turn_id': 't1', 'model': 'gpt-6-astra'}),
                 ('working', {'session_id': 'R1', 'prompt': prefix, 'turn_id': 't1'}),
                 ('stop', {'session_id': 'R1', 'turn_id': 't1'}),
                 ('unknown', {'session_id': 'R1'}),                                     # after a stop: skipped
                 ('limit', {'session_id': 'R1', 'error': '429 Too Many Requests SECRET-codex-limit', 'status_code': 429}),
                 ('ok', {'session_id': 'R1', 'verified': False}),                       # lifts the limit, no recovery
                 ('ok', {'session_id': 'R1', 'verified': True, 'model': 'gpt-6-astra'}),
                 ('working', {'session_id': 'R1', 'prompt': 'carry on', 'turn_id': 't2'}),
                 ('unknown', {'session_id': 'R1'}),                                     # mid-turn: an incomplete end
                 ('stop', {'session_id': 'OTHER', 'turn_id': 't9'})]                    # not the root session
        for kind, payload in steps:
            self.lead(r, kind, 'codex', g, payload)
        self.assertFalse((r / 'handoffs/.jarvis/lead-limit').exists())
        # dropped: another generation, a worker, the old one-argument form
        self.lead(r, 'working', 'codex', 'stale-gen', {'session_id': 'R9', 'prompt': prefix, 'turn_id': 'tx'})
        self.lead(r, 'working', 'codex', g, {'session_id': 'R9', 'prompt': prefix, 'turn_id': 'tx'}, env={'JARVIS_ROLE': 'worker'})
        self.j(r, 'hook', 'lead', 'working', stdin=json.dumps({'session_id': 'R9', 'prompt': prefix}))
        # the watcher's clear, confirmed by a new root: the same lead run, under its new session
        (r / 'handoffs/.jarvis/lead.state').write_text('reset: requested\noldroot: R1\n')
        self.lead(r, 'working', 'codex', g, {'session_id': 'R2', 'prompt': prefix, 'turn_id': 't3'})
        self.lead(r, 'stop', 'codex', g, {'session_id': 'R2', 'turn_id': 't3'})
        self.assertIn('root: R2', (r / 'handoffs/.jarvis/lead.state').read_text())
        self.assertEqual(self.runs(r, role='lead'), lead)
        rows = self.of(r, lead[0])
        self.assertEqual([(e['event'], e['turn_id'], e['quality']) for e in rows], [
            ('run.start', None, 'observed'), ('turn.start', 't1', 'observed'), ('model.observed', None, 'observed'),
            ('turn.end', 't1', 'observed'), ('provider.limit', None, 'observed'), ('model.observed', None, 'observed'),
            ('provider.recovered', None, 'observed'), ('turn.start', 't2', 'observed'), ('turn.end', 't2', 'incomplete'),
            ('turn.start', 't3', 'observed'), ('turn.end', 't3', 'observed')])
        limit = rows[4]['limit']
        self.assertEqual((limit['kind'], limit['code'], limit['status_code'], limit['evidence']), ('rate', 'TOO_MANY_REQUESTS', 429, 'structured'))
        self.assertEqual({e['session_key'] for e in rows[1:9]}, {t.digest('codex', 'R1')})
        self.assertEqual({e['session_key'] for e in rows[9:]}, {t.digest('codex', 'R2')})
        # a relaunch supersedes it; the old launch's callbacks go nowhere
        self.launched(r, 'codex', 'g-two')
        self.lead(r, 'launch', 'codex', 'g-two')
        self.lead(r, 'stop', 'codex', g, {'session_id': 'R2', 'turn_id': 't3'})
        self.assertEqual(len(self.runs(r, role='lead')), 2)
        self.assertEqual([e['outcome'] for e in self.of(r, lead[0], kinds=('run.end',))], ['superseded'])
        self.assertEqual(len(self.of(r, lead[0])), len(rows) + 1)
        self.clean(r, secrets=('SECRET-codex-prompt', 'SECRET-codex-limit'))
        # agy: PreInvocation once a turn, Stop's model, its 429 as a quota limit, a clean stop as recovery
        a = self.repo('agy', conf=['JARVIS_HOST=fake', 'JARVIS_LEAD_AGENT=agy'])
        self.launched(a, 'agy', 'ga')
        self.lead(a, 'launch', 'agy', 'ga', env={'JARVIS_MODEL': 'default'})
        quota = 'RESOURCE_EXHAUSTED (code 429): SECRET-agy-lead-quota'
        for kind, payload in (('working', None), ('working', None), ('stop', self.payload('agy-stop.json')),
                              ('working', None), ('stop', self.payload('agy-stop.json', error=quota))):
            self.j(a, 'hook', 'lead', kind, 'agy', 'ga', stdin=json.dumps(payload) if payload else '')
        self.assertTrue((a / 'handoffs/.jarvis/lead-limit').exists())
        n = len(self.events(a))
        self.j(a, 'hook', 'lead', 'stop', stdin=json.dumps(self.payload('agy-stop.json')))  # the old form, a launch recorded
        (a / 'handoffs/.jarvis/lead.launch').unlink()
        self.j(a, 'hook', 'lead', 'working')                                                  # the old form alone: a stamp only
        self.assertIn(' working', (a / 'handoffs/.jarvis/lead.stamp').read_text())
        rows = self.events(a)
        self.assertEqual(len(rows), n)
        self.assertEqual(len(self.runs(a, role='lead')), 1)
        self.assertEqual((rows[0]['source'], rows[0]['model'], rows[0]['model_source']), ('registry', None, 'unknown'))
        self.assertEqual([e['event'] for e in rows[1:]], ['turn.start', 'turn.end', 'model.observed', 'provider.recovered',
                                                         'turn.start', 'turn.end', 'model.observed', 'provider.limit'])
        limit = rows[-1]['limit']
        self.assertEqual((limit['kind'], limit['code'], limit['status_code']), ('quota', 'RESOURCE_EXHAUSTED', 429))
        self.assertEqual(rows[3]['model'], 'gemini-4-neon-low')
        self.clean(a, secrets=('SECRET-agy-lead-quota',))

    def test_05_statusline_tap(self):
        secret = 'SECRET-statusline-stdin'
        shown = 'USER STATUSLINE\n'
        cmd = "printf 'USER STATUSLINE\\n'"

        def tap(name, stdin, want, path=None):
            r = self.repo(name)
            p = self.j(r, 'statusline', stdin=stdin,
                       env={'JARVIS_STATUSLINE_CMD': cmd, 'PATH': path or self.env['PATH']})
            self.assertEqual((p.stdout, p.stderr), (shown, ''))
            row, = [e for e in self.events(r) if e['event'] == 'tap.observed']
            self.assertEqual((row['source'], row['agent']), ('statusline', 'claude'))
            self.assertGreater(row['tap']['received_at_ms'], 0)
            self.assertEqual({k: row['tap'][k] for k in ('valid_window', 'save_status', 'error_code')}, want)
            return r

        good = json.dumps({'model': {'display_name': secret}, 'rate_limits': {
            'five_hour': {'used_percentage': 12, 'resets_at': 9999999999},
            'seven_day': {'used_percentage': 34}}})

        # Run failed/write before self.jh/telemetry exists so both usage_save and the machine mirror
        # fail with EACCES, queuing a private mirror-pending envelope that the next call replays.
        write = self.repo('tap-write')
        self.jh.chmod(0o500)
        try:
            p = self.j(write, 'statusline', stdin=good,
                       env={'JARVIS_STATUSLINE_CMD': cmd})
        finally:
            self.jh.chmod(0o700)
        self.assertEqual(p.stdout, shown)
        row, = [e for e in self.events(write) if e['event'] == 'tap.observed']
        self.assertEqual((row['tap']['valid_window'], row['tap']['save_status'], row['tap']['error_code']),
                         (True, 'failed', 'write'))
        self.assertEqual(t.read_events(write, 'local', self.jh)['coverage']['mirror_pending'], 1)
        self.j(write, 'statusline', stdin=json.dumps({'model': {'display_name': secret}}),
               env={'JARVIS_STATUSLINE_CMD': cmd})
        self.assertEqual(t.read_events(write, 'local', self.jh)['coverage']['mirror_pending'], 0)

        saved = tap('tap-saved', good, {'valid_window': True, 'save_status': 'saved', 'error_code': None})
        self.assertEqual(json.loads((self.jh / 'usage.json').read_text())['five_hour']['used_percentage'], 12)
        no_window = tap('tap-empty', json.dumps({'model': {'display_name': secret}}),
                        {'valid_window': False, 'save_status': 'no-window', 'error_code': None})
        parse = tap('tap-parse', secret + '{',
                    {'valid_window': False, 'save_status': 'failed', 'error_code': 'parse'})

        # macOS provides /usr/bin/jq, so make a complete PATH view without that one name.
        nojq = self.root / 'nojq'
        nojq.mkdir()
        for directory in self.env['PATH'].split(os.pathsep):
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                src, dst = Path(directory) / name, nojq / name
                if name == 'jq' or dst.exists() or dst.is_symlink():
                    continue
                try:
                    if os.access(str(src), os.X_OK) and not src.is_dir():
                        dst.symlink_to(src)
                except OSError:
                    pass
        dependency = tap('tap-dependency', good,
                         {'valid_window': False, 'save_status': 'failed', 'error_code': 'dependency'}, str(nojq))
        # redraws: a second saved reading within the minute adds no row; a failed one always does,
        # and the saved one after it is recorded again
        def count():
            return len([e for e in self.events(saved) if e['event'] == 'tap.observed'])
        bar = {'JARVIS_STATUSLINE_CMD': cmd}
        self.j(saved, 'statusline', stdin=good, env=bar)
        self.assertEqual(count(), 1)
        self.j(saved, 'statusline', stdin=secret + '{', env=bar)
        self.assertEqual(count(), 2)
        self.j(saved, 'statusline', stdin=good, env=bar)
        self.assertEqual(count(), 3)
        stamp = saved / 'handoffs/.jarvis/tap.stamp'
        stamp.write_text(str(int(stamp.read_text()) - 60000))
        self.j(saved, 'statusline', stdin=good, env=bar)
        self.assertEqual(count(), 4)
        for r in (saved, no_window, parse, write, dependency):
            self.clean(r, secrets=(secret,))

    def _last_call(self, agent):
        rows = [json.loads(x) for x in (self.fake / 'calls.jsonl').read_text().splitlines()]
        return [x for x in rows if x['as'] == agent][-1]

    def _run_launch(self, r, script, env):
        tailbin = r / 'tailbin'
        tailbin.mkdir(exist_ok=True)
        (tailbin / 'tail').write_text('#!/bin/sh\nexit 0\n')
        (tailbin / 'tail').chmod(0o755)
        return self.run_(r, ['sh', str(script)], env=dict(env, PATH=str(tailbin) + os.pathsep + self.env['PATH']))

    def _check_launch_script(self, script, agent):
        lines = script.read_text().splitlines()
        unset_i = next((i for i, l in enumerate(lines) if l.startswith('unset ') and 'JARVIS_GENERATION' in l), None)
        home_i = next((i for i, l in enumerate(lines) if l.startswith('export JARVIS_HOME=') and 'JARVIS_GENERATION=' in l), None)
        launch_i = next((i for i, l in enumerate(lines) if 'hook event launch' in l), None)
        cli_i = next((i for i, l in enumerate(lines) if l.startswith(agent + ' ')), None)
        self.assertNotIn(None, (unset_i, home_i, launch_i, cli_i), lines)
        self.assertLess(unset_i, home_i)
        self.assertLess(home_i, launch_i)
        self.assertLess(launch_i, cli_i)

    def test_06_host_launch_scripts(self):
        sp = int(time.time())
        for agent, model, effort in (('claude', 'claude-sonnet-5-5', 'high'), ('codex', 'gpt-5.6-sol', 'high'),
                                     ('opencode', 'vendor/model', ''), ('agy', 'gemini-4-neon-low', '')):
            r = self.repo('tmux-' + agent)
            p = self.drv(r, 'tmux_spawn', agent, model, effort, 'offline prompt', 'worker-' + agent,
                         env={'SPAWN_BRIEF': 'handoffs/briefs/task.md', 'TMUX_PANE': '%lead'})
            self.assertEqual(p.stdout.strip(), '%42')
            rows_fake = [json.loads(x) for x in (self.fake / 'calls.jsonl').read_text().splitlines()]
            tmux_call = [x for x in rows_fake if x['as'] == 'tmux' and x['argv'][:1] == ['new-window']][-1]
            # tmux_spawn passes JARVIS_{AGENT,MODEL,EFFORT,PROMPT} via `tmux new-window -e`, not inside the script
            tmux_env = {}
            for i, a in enumerate(tmux_call['argv']):
                if a == '-e' and i + 1 < len(tmux_call['argv']) and '=' in tmux_call['argv'][i + 1]:
                    k, v = tmux_call['argv'][i + 1].split('=', 1)
                    tmux_env[k] = v
            self.assertEqual(tmux_env.get('JARVIS_MODEL'), model)
            launch = r / 'handoffs/.jarvis/launch' / ('worker-' + agent + '.sh')
            self._check_launch_script(launch, agent)
            self.record(r, '%42', agent, sp)
            self._run_launch(r, launch, dict(tmux_env, TMUX_PANE='%42', JARVIS_GENERATION='stale'))
            call = self._last_call(agent)
            rows = self.of(r, native='%42')
            inv, = [e for e in rows if e['event'] == 'invocation.start']
            self.assertNotEqual(call['env']['JARVIS_GENERATION'], 'stale')
            self.assertEqual(call['env']['JARVIS_GENERATION'], inv['generation'])
            self.assertEqual(call['env']['JARVIS_HOME'], str(self.jh))
            self.clean(r)

        r = self.repo('rex')
        p = self.drv(r, 'rex_spawn', 'codex', 'gpt-5.6-sol', 'high', 'offline prompt', 'rex-worker',
                     env={'SPAWN_BRIEF': 'handoffs/briefs/task.md', 'REX_BLOCK': 'block:lead'})
        self.assertEqual(p.stdout.strip(), 'rexblk1')
        launch = r / 'handoffs/.jarvis/launch/rex-worker.sh'
        self._check_launch_script(launch, 'codex')
        self.record(r, 'rexblk1', 'codex', sp, host='rex')
        self.run_(r, ['sh', str(launch)], env={'REX_BLOCK': 'block:rexblk1', 'JARVIS_GENERATION': 'stale'})
        call = self._last_call('codex')
        inv, = [e for e in self.of(r, native='rexblk1') if e['event'] == 'invocation.start']
        self.assertNotEqual(call['env']['JARVIS_GENERATION'], 'stale')
        self.assertEqual(call['env']['JARVIS_GENERATION'], inv['generation'])
        self.assertEqual(call['env']['JARVIS_HOME'], str(self.jh))
        self.clean(r)

        r = self.repo('superset')
        p = self.drv(r, 'superset_spawn', 'agy', 'gemini-4-neon-low', '', 'offline prompt', 'ss-worker',
                     env={'SPAWN_BRIEF': 'handoffs/briefs/task.md', 'WS': 'workspace-1'})
        self.assertEqual(p.stdout.strip(), 'term-s1')
        launch = r / 'handoffs/.jarvis/launch/ss-worker.sh'
        self._check_launch_script(launch, 'agy')
        self.record(r, 'term-s1', 'agy', sp, host='superset')
        self._run_launch(r, launch, {'SUPERSET_TERMINAL_ID': 'term-s1', 'JARVIS_GENERATION': 'stale'})
        call = self._last_call('agy')
        inv, = [e for e in self.of(r, native='term-s1') if e['event'] == 'invocation.start']
        self.assertNotEqual(call['env']['JARVIS_GENERATION'], 'stale')
        self.assertEqual(call['env']['JARVIS_GENERATION'], inv['generation'])
        self.assertEqual(call['env']['JARVIS_HOME'], str(self.jh))
        self.clean(r)

    def _node(self, r, plugin, name, steps, env=None):
        node = shutil.which('node')
        if node is None:
            self.skipTest('node is not installed')
        driver = self.root / 'node-driver.mjs'
        driver.write_text(NODE)
        data = self.root / ('steps-%d.json' % time.time_ns())
        data.write_text(json.dumps(steps))
        return self.run_(r, [node, str(driver), str(plugin), name, str(data)], env=env, timeout=120)

    def test_07_opencode_plugins(self):
        if shutil.which('node') is None:
            self.skipTest('node is not installed')
        r = self.repo('worker-plugin')
        plugin = r / 'handoffs/.jarvis/launch/opencode-events.js'
        plugin.parent.mkdir(parents=True, exist_ok=True)
        plugin.write_text(self.drv(r, 'tmux_opencode_plugin').stdout)
        sp = int(time.time())
        self.record(r, '%oc', 'opencode', sp)
        me = {'JARVIS_ROLE': 'worker', 'JARVIS_RUN': '%oc', 'JARVIS_BRIEF': 'handoffs/briefs/task.md',
              'JARVIS_GENERATION': 'g-oc'}
        self.hook(r, 'launch', env=me)
        sid = 'ses_root_worker'
        secret = 'SECRET-opencode-quota-text'
        steps = [
            {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'busy'}}},
            {'type': 'message.updated', 'properties': {'info': {'role': 'assistant', 'sessionID': sid,
                'providerID': 'vendor', 'modelID': 'model-x', 'time': {'completed': 1}}}},
            {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'idle'}}},
            {'type': 'session.error', 'properties': {'sessionID': sid, 'error': {'data': {
                'statusCode': 429, 'message': 'insufficient_quota ' + secret, 'requestID': 'worker-request',
                'headers': {'Retry-After': '45', 'authorization': 'SECRET-header'}}}}},
            {'type': 'session.error', 'properties': {'sessionID': sid, 'error': {'data': {
                'statusCode': 503, 'message': 'ordinary upstream failure'}}}},
            {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'busy'}}},
            {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'idle'}}},
        ]
        self._node(r, plugin, 'JarvisEvents', steps, me)
        self.assertEqual(self.evfile(r), [(x, '%oc') for x in ('working', 'stop', 'working', 'stop')])
        rows = self.of(r, native='%oc')
        self.assertEqual([e['event'] for e in rows], [
            'run.start', 'invocation.start',
            'turn.start', 'turn.end', 'model.observed', 'provider.recovered',
            'provider.limit',
            'turn.start', 'turn.end', 'model.observed'])
        limit, = [e for e in rows if e['event'] == 'provider.limit']
        self.assertEqual((limit['limit']['kind'], limit['limit']['code'], limit['limit']['status_code']),
                         ('quota', 'insufficient_quota', 429))
        self.assertEqual(limit['limit']['episode_id'], 'worker-request')
        self.assertEqual(limit['limit']['retry_at_ms'] - limit['observed_at_ms'], 45000)
        self.assertEqual([e['model'] for e in rows if e['event'] == 'model.observed'], ['vendor/model-x', 'vendor/model-x'])
        self.assertEqual(len([e for e in rows if e['event'] == 'provider.recovered']), 1)
        self.clean(r, secrets=(secret, 'SECRET-header'))

        r = self.repo('lead-plugin', conf=['JARVIS_LEAD_AGENT=opencode'])
        gen, prefix, sid = 'g-lead-oc', 'You are Jarvis, on opencode', 'ses_lead_root'
        self.launched(r, 'opencode', gen)
        self.lead(r, 'launch', 'opencode', gen, env={'JARVIS_MODEL': 'vendor/lead'})
        plugdir = r / 'lead-plugin'
        plugdir.mkdir()
        shutil.copyfile(str(BIN / 'lead-opencode.mjs'), str(plugdir / 'lead-opencode.mjs'))
        (plugdir / 'lead-opencode.json').write_text(json.dumps({
            'jarvis': str(r / 'handoffs/bin/jarvis'), 'agent': 'opencode', 'generation': gen, 'prefix': prefix}))
        plugin = plugdir / 'lead-opencode.mjs'
        bind = {'hook': 'chat.message', 'input': {'sessionID': sid, 'agent': 'build'},
                'output': {'parts': [{'type': 'text', 'text': prefix + ' SECRET-lead-prompt'}]}}
        retry = {'type': 'session.status', 'properties': {'sessionID': sid,
                 'status': {'type': 'retry', 'message': '429 rate limit exceeded SECRET-lead-retry',
                            'request_id': 'lead-request', 'retryAfter': 75}}}
        idle = {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'idle'}}}
        self._node(r, plugin, 'JarvisLeadEvents', [bind, retry, idle])
        self.assertTrue((r / 'handoffs/.jarvis/lead-limit').exists())
        self.assertEqual(len([e for e in self.events(r) if e['event'] == 'provider.limit']), 1)
        before = len([e for e in self.events(r) if e['event'] == 'provider.recovered'])
        self.assertEqual(before, 0)
        busy = {'type': 'session.status', 'properties': {'sessionID': sid, 'status': {'type': 'busy'}}}
        self._node(r, plugin, 'JarvisLeadEvents', [busy, idle])
        self.assertFalse((r / 'handoffs/.jarvis/lead-limit').exists())
        self.assertEqual(len([e for e in self.events(r) if e['event'] == 'provider.recovered']), before)
        answer = {'type': 'message.updated', 'properties': {'info': {'role': 'assistant', 'sessionID': sid,
                  'id': 'msg-one', 'providerID': 'newvendor', 'modelID': 'answer', 'time': {'completed': 1}}}}
        self._node(r, plugin, 'JarvisLeadEvents', [busy, answer, idle])
        rows = self.events(r)
        self.assertEqual(len(self.runs(r, role='lead')), 1)
        self.assertEqual(len([e for e in rows if e['event'] == 'turn.end']), 3)
        self.assertEqual(len([e for e in rows if e['event'] == 'provider.recovered']), before + 1)
        self.assertEqual([e['model'] for e in rows if e['event'] == 'model.observed'][-1], 'newvendor/answer')
        recovered = [e for e in rows if e['event'] == 'provider.recovered'][-1]
        self.assertEqual(rows[rows.index(recovered) - 1]['event'], 'model.observed')
        self.assertEqual((recovered['model'], recovered['provider'], recovered['quota_bucket']),
                         ('newvendor/answer', 'newvendor', 'opencode:newvendor:default'))
        mirrored = self.events(r, 'machine')
        limited = [e for e in mirrored if e['event'] == 'provider.limit'][-1]
        self.assertEqual((limited['provider'], limited['quota_bucket']), ('vendor', 'opencode:vendor:default'))
        self.assertEqual(limited['limit']['episode_id'], t.digest(limited['checkout_id'], 'lead-request'))
        self.assertEqual(limited['limit']['retry_at_ms'] - limited['observed_at_ms'], 75000)
        recovered = [e for e in mirrored if e['event'] == 'provider.recovered'][-1]
        self.assertEqual((recovered['provider'], recovered['quota_bucket']), ('newvendor', 'opencode:newvendor:default'))
        self.assertEqual(recovered['turn_id'], t.digest(recovered['checkout_id'], 'msg-one'))
        self.clean(r, secrets=('SECRET-lead-prompt', 'SECRET-lead-retry'))

    def _handoff(self, r, name, files, outcome_brief='handoffs/briefs/task.md'):
        p = r / 'handoffs' / name
        p.write_text('# Producer merge\nstatus: done\nagent: codex gpt-5.6-sol\nbrief: %s\n'
                     '## What changed\nFixture.\n## Files\n%s' %
                     (outcome_brief, ''.join('- %s — modified\n' % f for f in files)))
        return 'handoffs/' + name

    def test_08_merge_attribution(self):
        r = self.repo('merge-attributed', conf=['JARVIS_HOST=fake'])
        sp = int(time.time()) - 2
        self.record(r, 'merge-run', 'codex', sp, host='fake')
        run_id = self.runs(r, native_run='merge-run')[0]
        (r / 'work').mkdir()
        (r / 'work/a.txt').write_text('changed\n')
        ho = self._handoff(r, 'merge-a.md', ['work/a.txt'])
        self.j(r, 'merge', ho, '--no-push')
        row, = [e for e in self.events(r) if e['event'] == 'handoff.merged']
        dest, sha = 'handoffs/merged/merge-a.md', self.git(r, 'rev-parse', '--short', 'HEAD')
        self.assertEqual(row['handoff']['merge_id'], hashlib.sha256((dest + '\0' + sha).encode()).hexdigest()[:32])
        self.assertEqual(row['handoff']['attributed_run_ids'], [run_id])
        self.assertIsNone(row['handoff']['review_outcome'])
        self.clean(r)

        r = self.repo('merge-close-fail', conf=['JARVIS_HOST=fake'])
        sp = int(time.time()) - 2
        self.record(r, 'close-run', 'codex', sp, host='fake')
        close_run_id = self.runs(r, native_run='close-run')[0]
        (r / 'work').mkdir()
        (r / 'work/b.txt').write_text('changed\n')
        ho = self._handoff(r, 'merge-b.md', ['work/b.txt'])
        self.j(r, 'merge', ho, '--no-push', '--outcome', 'clean', env={'FAKE_CLOSE_FAIL': '1'})
        row, = [e for e in self.events(r) if e['event'] == 'handoff.merged']
        dest, sha = 'handoffs/merged/merge-b.md', self.git(r, 'rev-parse', '--short', 'HEAD')
        self.assertEqual(row['handoff']['merge_id'], hashlib.sha256((dest + '\0' + sha).encode()).hexdigest()[:32])
        self.assertEqual(row['handoff']['attributed_run_ids'], [close_run_id])
        self.assertEqual(row['handoff']['review_outcome'], 'clean')
        self.clean(r)

        r = self.repo('merge-no-commit', conf=['JARVIS_HOST=fake'], ignore='handoffs/\nwork/\n')
        head = self.git(r, 'rev-parse', 'HEAD')
        (r / 'work').mkdir()
        (r / 'work/c.txt').write_text('ignored\n')
        ho = self._handoff(r, 'merge-c.md', ['work/c.txt'])
        self.j(r, 'merge', ho, '--no-push')
        self.assertEqual(self.git(r, 'rev-parse', 'HEAD'), head)
        row, = [e for e in self.events(r) if e['event'] == 'handoff.merged']
        dest = 'handoffs/merged/merge-c.md'
        self.assertEqual(row['handoff']['merge_id'], hashlib.sha256((dest + '\0').encode()).hexdigest()[:32])
        self.assertEqual(row['handoff']['attributed_run_ids'], [])
        self.assertIsNone(row['handoff']['review_outcome'])
        self.clean(r)

    def _brief(self, r, slug, agent, model):
        (r / 'handoffs/briefs' / (slug + '.md')).write_text(
            '# %s\nworker: %s\nmodel: %s\n\n## Goal\nOffline fixture.\n\n## Scope\n- May touch: `work/%s.txt`\n' %
            (slug, agent, model, slug))

    def _spawn(self, r, slug):
        p = self.j(r, 'spawn', 'handoffs/briefs/' + slug + '.md', timeout=120)
        m = __import__('re').search(r'headless run (hl-[0-9a-f]+)', p.stdout + p.stderr)
        self.assertIsNotNone(m, p.stdout + p.stderr)
        return m.group(1)

    def _wait_headless(self, r, run, invocation=1, timeout=30):
        end = time.time() + timeout
        cur = r / 'handoffs/.jarvis/headless' / run / 'current.json'
        while time.time() < end:
            try:
                data = json.loads(cur.read_text())
                if data.get('invocation') == invocation and data.get('phase') in ('exited', 'interrupted', 'closed'):
                    p = subprocess.run([sys.executable, '-I', '-B', str(r / 'handoffs/bin/jarvis-headless.py'),
                                        'describe', '--root', str(r), '--run', run],
                                       env=self.env, capture_output=True, text=True, timeout=30)
                    if p.returncode == 0:
                        desc = json.loads(p.stdout)
                        if not desc.get('supervisor', {}).get('alive'):
                            return data
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail('headless run did not exit: %s invocation %s' % (run, invocation))

    def test_09_headless_supervisor(self):
        r = self.repo('headless', conf=['JARVIS_HOST=headless'])
        (self.jh / 'usage.json').write_text(json.dumps({'five_hour': {'used_percentage': 10,
            'resets_at': int(time.time()) + 14400}, 'ts': int(time.time())}))
        self.j(r, 'start', env={'JARVIS_HOST': 'headless'})
        ids = {'codex': '11111111-2222-4333-8444-555555555555',
               'agy': '22222222-3333-4444-8555-666666666666', 'opencode': 'ses_abcdefghijklmnopqrst'}
        streams = {
            'claude': [
                {'type': 'system', 'subtype': 'init', 'session_id': '{SID}', 'model': 'claude-sonnet-5-5'},
                {'type': 'assistant', 'session_id': '{SID}', 'parent_tool_use_id': None,
                 'message': {'model': 'claude-sonnet-5-5', 'content': [{'type': 'text', 'text': 'first'}]}},
                {'type': 'assistant', 'session_id': '{SID}', 'parent_tool_use_id': None,
                 'message': {'model': 'claude-sonnet-5-5', 'content': [{'type': 'text', 'text': 'second'}]}},
                {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': '{SID}', 'result': 'done',
                 'total_cost_usd': 0.25, 'usage': {'input_tokens': 11, 'output_tokens': 2}}],
            'codex': [
                {'type': 'thread.started', 'thread_id': ids['codex']}, {'type': 'turn.started'},
                {'type': 'error', 'message': 'RESOURCE_EXHAUSTED SECRET-headless-error', 'request_id': 'failed-one', 'retry_after': 60},
                {'type': 'error', 'message': 'RESOURCE_EXHAUSTED SECRET-headless-error', 'request_id': 'failed-two', 'retry_after_ms': 90000},
                {'type': 'turn.completed', 'usage': {'input_tokens': 5, 'output_tokens': 3}}],
            'opencode': [
                {'type': 'step_start', 'sessionID': ids['opencode'], 'part': {}},
                {'type': 'step_finish', 'sessionID': ids['opencode'],
                 'part': {'id': 'step-one', 'tokens': {'input': 7, 'output': 4}, 'cost': 0.5}}],
            'agy': [
                {'event': 'init', 'conversation_id': ids['agy']},
                {'event': 'result', 'conversation_id': ids['agy'],
                 'result': {'status': 'success', 'response': 'done', 'usage': {'input_tokens': 9}}}],
        }
        models = {'claude': 'claude-sonnet-5-5', 'codex': 'gpt-5.6-sol',
                  'opencode': 'vendor/model', 'agy': 'gemini-4-neon-low'}
        runs = {}
        for agent in ('claude', 'codex', 'opencode', 'agy'):
            slug = 'hl-' + agent
            self._brief(r, slug, agent, models[agent])
            (self.fake / (agent + '.1.jsonl')).write_text(''.join(json.dumps(x) + '\n' for x in streams[agent]))
            runs[agent] = self._spawn(r, slug)
            self._wait_headless(r, runs[agent])

        rows = self.events(r)
        for agent, run in runs.items():
            rr = self.of(r, native=run)
            self.assertEqual(len([e for e in rr if e['event'] == 'invocation.start']), 1)
            end, = [e for e in rr if e['event'] == 'invocation.end']
            self.assertEqual((end['timing_basis'], end['outcome']), ('cli_lifetime', 'completed'))
            self.assertIsNotNone(end['active_sec'])
            turns = [e['event'] for e in rr if e['event'] in ('turn.start', 'turn.end')]
            self.assertEqual(turns, [] if agent == 'opencode' else ['turn.start', 'turn.end'], agent)
        self.assertEqual([e['activity']['kind'] for e in self.of(r, native=runs['claude']) if e['event'] == 'claude.activity'],
                         ['request', 'completion'])
        limits = self.of(r, native=runs['codex'], kinds=('provider.limit',))
        self.assertEqual([e['limit']['episode_id'] for e in limits], ['failed-one', 'failed-two'])
        self.assertEqual([e['limit']['retry_at_ms'] - e['observed_at_ms'] for e in limits], [60000, 90000])
        for agent in ('claude', 'codex', 'agy'):
            self.assertEqual(len([e for e in self.of(r, native=runs[agent]) if e['event'] == 'provider.recovered']), 1, agent)
        usage = [e['usage'] for e in rows if e['event'] == 'usage.observed']
        self.assertTrue(any(u['scope'] == 'invocation' and u['mode'] == 'cumulative' and u['usd_basis'] == 'cli_reported'
                            and u['usd'] == 0.25 and u['input_tokens'] == 11 for u in usage))
        self.assertTrue(any(u['scope'] == 'turn' and u['mode'] == 'delta' and u['unit_id'] == 'turn-1'
                            and u['input_tokens'] == 5 for u in usage))
        self.assertTrue(any(u['scope'] == 'step' and u['mode'] == 'delta' and u['unit_id'] == 'step-one'
                            and u['usd_basis'] == 'cli_reported' and u['usd'] == 0.5 for u in usage))
        self.assertTrue(any(u['scope'] == 'invocation' and u['mode'] == 'cumulative'
                            and u['input_tokens'] == 9 for u in usage))
        self.assertTrue(any(e['event'] == 'model.observed' and e['model'] == 'claude-sonnet-5-5' for e in rows))

        # Resume one run: same telemetry run, a fresh generation and invocation-local totals.
        (self.fake / 'codex.2.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in [
            {'type': 'thread.started', 'thread_id': ids['codex']}, {'type': 'turn.started'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 2, 'output_tokens': 1}}]))
        self.j(r, 'send', runs['codex'], 'continue')
        self._wait_headless(r, runs['codex'], 2)
        rr = self.of(r, native=runs['codex'])
        starts = [e for e in rr if e['event'] == 'invocation.start']
        ends = [e for e in rr if e['event'] == 'invocation.end']
        self.assertEqual([e['invocation'] for e in starts], [1, 2])
        self.assertEqual([e['invocation'] for e in ends], [1, 2])
        self.assertTrue(all(e['timing_basis'] == 'cli_lifetime' and e['active_sec'] is not None for e in ends))
        self.assertEqual(len({e['run_id'] for e in starts}), 1)
        self.assertEqual(len({e['generation'] for e in starts}), 2)
        self.assertEqual([e['usage']['input_tokens'] for e in rr if e['event'] == 'usage.observed' and e['usage']['scope'] == 'turn'], [5, 2])
        rec = (r / 'handoffs/.jarvis/runs' / runs['codex']).read_text()
        self.assertIn('state: running', rec)
        reduced = t.reduce_runs(self.events(r), self.now_ms())
        self.assertTrue(all(reduced[self.runs(r, native_run=run)[0]]['open'] for run in runs.values()))

        for run in runs.values():
            self.j(r, 'close', run)
        self.assertTrue(all((r / 'handoffs/.jarvis/runs' / run).read_text().find('state: closed') >= 0 for run in runs.values()))
        reduced = t.reduce_runs(self.events(r), self.now_ms())
        self.assertTrue(all(not reduced[self.runs(r, native_run=run)[0]]['open'] for run in runs.values()))

        # Resolution succeeds at prepare time, but exec fails in the supervisor.
        (self.bin / 'codex').write_text('#!/nonexistent/python\n')
        (self.bin / 'codex').chmod(0o755)
        self._brief(r, 'hl-launch-fail', 'codex', 'gpt-5.6-sol')
        p = self.j(r, 'spawn', 'handoffs/briefs/hl-launch-fail.md', code=1, timeout=120)
        m = __import__('re').search(r'hl-[0-9a-f]+', p.stdout + p.stderr)
        self.assertIsNotNone(m, p.stdout + p.stderr)
        failed = m.group(0)
        self._wait_headless(r, failed)
        fr = self.of(r, native=failed)
        self.assertEqual([e['event'] for e in fr], ['run.start', 'invocation.start', 'invocation.end', 'run.end'])
        self.assertEqual((fr[2]['outcome'], fr[3]['outcome']), ('failed', 'failed'))
        self.clean(r, secrets=('SECRET-headless-error',))


    def test_10_hook_retry_metadata_and_route_switch(self):
        r = self.repo('hooks', conf=['JARVIS_LEAD_AGENT=opencode'])
        sp = int(time.time())
        self.record(r, 'retry-worker', 'agy', sp)
        me = {'JARVIS_ROLE': 'worker', 'JARVIS_RUN': 'retry-worker', 'JARVIS_GENERATION': 'retry-generation',
              'JARVIS_BRIEF': 'handoffs/briefs/task.md'}
        self.hook(r, 'launch', env=me)
        cases = [({'retry_after': '30'}, 30000, 'observed'),
                 ({'retryAfter': 45}, 45000, 'observed'),
                 ({'retry_after_ms': 250}, 250, 'observed'),
                 ({'headers': {'Retry-After': '60', 'Authorization': 'SECRET-header'}}, 60000, 'observed'),
                 ({'retry_after': 'SECRET-bad-retry'}, None, 'incomplete'),
                 ({'retry_after': 604801}, None, 'incomplete'),
                 ({'reset_at': 90}, None, 'incomplete'),
                 ({'retry_after': None}, None, 'observed'), ({}, None, 'observed')]
        for index, (meta, offset, quality) in enumerate(cases):
            payload = dict(meta, error='RESOURCE_EXHAUSTED SECRET-error', modelName='model-b',
                           provider='route-b', request_id='request-%d' % index)
            result = self.hook(r, 'stop', payload, env=me)
            self.assertEqual((result.stdout, result.stderr), ('', ''))
            event = self.of(r, native='retry-worker', kinds=('provider.limit',))[-1]
            self.assertEqual(event['limit']['episode_id'], 'request-%d' % index)
            self.assertEqual(event['quality'], quality)
            self.assertEqual(event['limit']['retry_at_ms'], event['observed_at_ms'] + offset if offset else None)
        self.hook(r, 'stop', dict(error='', terminationReason='done', modelName='model-c', provider='route-c'), env=me)
        events = self.of(r, native='retry-worker')
        self.assertEqual([e['event'] for e in events[-2:]], ['model.observed', 'provider.recovered'])
        self.assertEqual((events[-1]['model'], events[-1]['provider'], events[-1]['quota_bucket']),
                         ('model-c', 'route-c', 'agy:route-c:default'))
        # Root ok must use explicit provider even when the model has no prefix.
        gen, sid = 'route-generation', 'root-session'
        self.launched(r, 'opencode', gen)
        self.lead(r, 'launch', 'opencode', gen, env={'JARVIS_MODEL': 'route-a/model-a'})
        self.lead(r, 'working', 'opencode', gen, dict(session_id=sid, prompt='You are Jarvis, on opencode'))
        target = int(time.time() * 1000) + 120000
        self.lead(r, 'limit', 'opencode', gen, dict(session_id=sid, status_code=429,
                  error='SECRET-error', request_id='root-request', resets_at=target))
        self.lead(r, 'ok', 'opencode', gen, dict(session_id=sid, verified=True, model='answer', provider='route-b'))
        run = self.runs(r, role='lead')[0]
        events = self.of(r, run)
        limited = next(e for e in events if e['event'] == 'provider.limit')
        self.assertEqual(limited['limit']['retry_at_ms'], target)
        self.assertEqual(limited['limit']['episode_id'], 'root-request')
        self.assertEqual(limited['quota_bucket'], 'opencode:route-a:default')
        self.assertEqual([e['event'] for e in events[-2:]], ['model.observed', 'provider.recovered'])
        self.assertEqual((events[-1]['model'], events[-1]['provider'], events[-1]['quota_bucket']),
                         ('answer', 'route-b', 'opencode:route-b:default'))
        self.clean(r, secrets=('SECRET-error', 'SECRET-header', 'SECRET-bad-retry'))
        # agy's lead Stop has a different parser/registration path from the worker hook.
        a = self.repo('agy-retry', conf=['JARVIS_LEAD_AGENT=agy'])
        self.launched(a, 'agy', 'agy-generation')
        self.lead(a, 'launch', 'agy', 'agy-generation')
        self.lead(a, 'working', 'agy', 'agy-generation')
        self.lead(a, 'stop', 'agy', 'agy-generation', dict(error='RESOURCE_EXHAUSTED SECRET-agy',
                  modelName='model-a', retry_after_ms=45000, requestID='agy-request'))
        limited = [e for e in self.events(a) if e['event'] == 'provider.limit'][-1]
        self.assertEqual(limited['limit']['episode_id'], 'agy-request')
        self.assertEqual(limited['limit']['retry_at_ms'] - limited['observed_at_ms'], 45000)
        self.lead(a, 'stop', 'agy', 'agy-generation', dict(error='', terminationReason='done',
                  modelName='model-b', provider='agy-route'))
        events = self.events(a)
        self.assertEqual([e['event'] for e in events[-2:]], ['model.observed', 'provider.recovered'])
        self.assertEqual((events[-1]['model'], events[-1]['provider'], events[-1]['quota_bucket']),
                         ('model-b', 'agy-route', 'agy:agy-route:default'))
        self.clean(a, secrets=('SECRET-agy',))


if __name__ == '__main__':
    names = sys.argv[4:]
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromNames(names, sys.modules[__name__]) if names else \
        unittest.TestSuite([loader.loadTestsFromTestCase(Telemetry), loader.loadTestsFromTestCase(Producers)])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
PY
rc=$?
[ "$rc" = 0 ] && echo 'telemetrytest: all passed'
exit "$rc"
}
