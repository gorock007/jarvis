#!/usr/bin/env bash
# Offline telemetry fixtures only: no provider, process inspection or real state.
# Run with either bash; TELEMETRY_PYTHON=/usr/bin/python3 selects stock Python.
set -u
{
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-telemetrytest.XXXXXX")" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc"
export JARVIS_HOST=headless JARVIS_MODELS_REFRESH_H=0
unset REX_BLOCK TMUX TMUX_PANE SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID ULTRON_SESSION_ID JARVIS_ROLE JARVIS_RUN JARVIS_BRIEF CLAUDECODE CLAUDE_CODE_SESSION_ID JARVIS_VERIFY_CONTEXT
mkdir -p "$HOME" "$JARVIS_HOME" "$CLAUDE_CONFIG_DIR"
py=${TELEMETRY_PYTHON:-python3}
"$py" -I -B - "$here/../plugins/jarvis/skills/setup/templates/handoffs/bin" "$tmp" "$BASH" <<'PY'
import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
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
        with t.locked(machine):
            ledger.replay()
            self.assertIn('mirror_unavailable', ledger.warnings)
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(len(list((ledger.directory / 'mirror-pending').glob('*.json'))), 1)
        # Machine contention never retains the local lock.
        with t.locked(ledger.directory, 0):
            pass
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
        self.assertLessEqual(len(ids), 1)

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
        for name in ('defaults core hosts host-superset host-ultron host-tmux host-rex host-headless lead band status spawn leftovers runs merge doctor budget watch fable hooks usage lock').split():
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


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Telemetry)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
PY
rc=$?
[ "$rc" = 0 ] && echo 'telemetrytest: all passed'
exit "$rc"
}
