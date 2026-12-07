#!/usr/bin/env bash
# Offline telemetry fixtures only: no provider, process inspection or real state.
# Run with either bash; TELEMETRY_PYTHON=/usr/bin/python3 selects stock Python.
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
py=${TELEMETRY_PYTHON:-python3}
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
        self.assertNotIn('%3', (r / 'handoffs/.jarvis/session.json').read_text())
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
        # codex: the launch lines themselves register the verified lead (another JARVIS_HOME in the caller's env)
        (r / 'handoffs/jarvis.conf').write_text(conf + 'JARVIS_LEAD_AGENT=codex\n')
        self.launched(r, 'codex', 'preview')
        self.run_(r, ['sh', '-c', '%s\n%s hook lead launch codex preview </dev/null' % (home, jarvis)],
                  env={'JARVIS_HOME': str(self.root / 'elsewhere'), 'JARVIS_MODEL': 'gpt-6-astra'})
        self.assertFalse((self.root / 'elsewhere').exists())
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
            ('turn.end', 't1', 'observed'), ('provider.limit', None, 'observed'), ('provider.recovered', None, 'observed'),
            ('model.observed', None, 'observed'), ('turn.start', 't2', 'observed'), ('turn.end', 't2', 'incomplete'),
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
