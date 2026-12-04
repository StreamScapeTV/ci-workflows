from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / '.github/workflows/apple.yml').read_text())
STEPS = {s.get('name'): s for s in WORKFLOW['jobs']['execute']['steps'] if s.get('name')}
COMMAND = STEPS['Run fixed Apple lane']


class AppleLogCheckpointTests(unittest.TestCase):
    def test_the_lane_log_streams_live_to_loki_and_stops_before_the_scrub(self):
        names = list(STEPS)
        connect = STEPS['Connect Loki for the live CI log stream']
        stop = STEPS['Stop the live CI log stream to Loki']
        self.assertEqual(connect['with']['phase'], 'connect')
        self.assertTrue(connect['continue-on-error'])
        self.assertEqual(stop['with']['phase'], 'stop')
        self.assertLess(names.index('Connect Loki for the live CI log stream'), names.index('Run fixed Apple lane'))
        self.assertLess(names.index('Run fixed Apple lane'), names.index('Stop the live CI log stream to Loki'))
        self.assertLess(names.index('Stop the live CI log stream to Loki'), names.index('Scrub configured CI secrets from private log'))
        script = COMMAND['run']
        # launched where CI_SECRET_* exists: values on stdin, minimal environment, scrubbed before the push
        self.assertIn('--secrets-stdin', script)
        self.assertIn('env -i PATH=', script)
        self.assertLess(script.index('--secrets-stdin'), script.index('run_logged() {'))
        self.assertEqual(COMMAND['env']['LOKI_LIVE'], "${{ steps.loki_connect.outcome == 'success' && 'true' || 'false' }}")
        # the end-of-run push remains only for a run that was not streamed live
        self.assertIn("steps.commands.outputs.loki_live != 'true'", STEPS['Start pushing the scrubbed CI log to Loki']['if'])

    def test_seed_and_terminal_upload_share_exact_private_object_identity(self):
        seed = STEPS['Seed stable private Apple CI log object']
        start = STEPS['Start pushing the scrubbed CI log to Loki']
        stop = STEPS['Flush the CI log to Loki']
        # the final log goes to Loki (the reader of agent-runner ci logs), never to S3 again
        self.assertEqual(start['with']['phase'], 'start')
        self.assertEqual(stop['with']['phase'], 'stop')
        for key in ('repository', 'stage'):
            self.assertEqual(start['with'][key], stop['with'][key])
        self.assertEqual(start['with']['request_id'], stop['with']['request_id'])
        self.assertEqual(stop['id'], 'log_upload')
        self.assertTrue(seed['continue-on-error'])
        # Both mobile stores share a request ID and stage. The Apple checkpoint
        # must never replace Android's final diagnostic at that same prefix.
        android = yaml.safe_load((ROOT / '.github/workflows/android.yml').read_text())
        android_log = next(s for s in android['jobs']['ci']['steps'] if s.get('id') == 'log_upload')
        self.assertEqual(seed['with']['file_name'], 'apple-checkpoint.log')
        self.assertNotEqual(seed['with']['file_name'], android_log['with']['file_name'])
        names = list(STEPS)
        self.assertLess(names.index('Prepare private Apple log checkpoint seed'), names.index('Run fixed Apple lane'))
        self.assertIn('source=%s', STEPS['Prepare private Apple log checkpoint seed']['run'])
        self.assertIn('steps.source_identity.outputs.source_sha', STEPS['Prepare private Apple log checkpoint seed']['env']['SOURCE_SHA'])
        self.assertIn('inputs.upload_private_log', STEPS['Check out Central Apple helpers']['if'])

    def test_checkpoint_scrubs_same_existing_secrets_before_external_upload(self):
        scrub = STEPS['Scrub configured CI secrets from private log']['env']
        for key, value in scrub.items():
            if key == 'CI_SECRET_MOBILE_BUMP_TOKEN':  # created after native execution
                continue
            self.assertEqual(COMMAND['env'][key], value)
        self.assertIn('repository_log_checkpoint.py', COMMAND['run'])
        self.assertIn('steps.log_seed.outputs.object_key', COMMAND['env']['CHECKPOINT_OBJECT_KEY'])
        self.assertIn('steps.log_seed.outputs.file_sha256', COMMAND['env']['CHECKPOINT_SEED_SHA256'])
        self.assertIn("steps.log_seed.outcome == 'success'", COMMAND['env']['CHECKPOINT_ENABLED'])

    def test_lane_exit_joins_checkpoint_and_preserves_success_or_failure(self):
        prefix = COMMAND['run'].split('run_logged() {', 1)[0]
        for status in (0, 23):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                helper = root / 'central-ci/scripts/ci/repository_log_checkpoint.py'
                helper.parent.mkdir(parents=True)
                # External uploader process double: tests the actual workflow's
                # launch/signal/join path; real scrub/upload behavior has shared tests.
                helper.write_text('import os,signal,time\nfrom pathlib import Path\n'
                                  'signal.signal(signal.SIGTERM, lambda *_: exit(0))\n'
                                  'Path(os.environ["RUNNER_TEMP"],"started").touch()\n'
                                  'while True: time.sleep(.01)\n')
                script = prefix + '\nwhile ! test -f "$RUNNER_TEMP/started"; do sleep .01; done\n'
                script += 'exit ' + str(status) + '\n'
                result = subprocess.run(['bash', '-c', script], cwd=root, env={**os.environ,
                    'CENTRAL_APPLE_HELPERS': str(root / 'central-ci'), 'CI_LOG': str(root / 'log'), 'RUNNER_TEMP': td, 'CHECKPOINT_ENABLED': 'true',
                    'CHECKPOINT_OBJECT_KEY': 'logs/repo/run/fixed.txt', 'CHECKPOINT_SEED_SHA256': '0' * 64,
                    'CHECKPOINT_S3_ACCESS_KEY': 'fixture-client',
                    'CHECKPOINT_S3_SECRET_KEY': 'fixture-secret'},
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertNotIn('fixture-secret', result.stdout + result.stderr)
