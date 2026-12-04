from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'scripts/ci/ci_step_log.py'
SCRUB = ROOT / 'scripts/ci/ci_scrub_log.py'
SECRET = 'fixture-secret-value-123'


def helper(*args, log, env=None):
    return subprocess.run([sys.executable, str(HELPER), *args], capture_output=True, text=True,
                          env={**os.environ, 'CI_LOG': str(log), **(env or {})}, timeout=30)


class StepLogTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.log = Path(self.td.name) / 'ci.log'
        self.log.write_text('## stage release\n')

    def tearDown(self):
        self.td.cleanup()

    def test_failed_step_section_has_name_exit_code_and_output_and_streams_to_stdout(self):
        r = helper('run', '--stage', 'apple', '--step', 'Prepare signing', '--', 'bash', '-c',
                   'echo boom; echo "bad token ' + SECRET + '" >&2; exit 7', log=self.log)
        self.assertEqual(r.returncode, 7)
        self.assertIn('boom', r.stdout)
        text = self.log.read_text()
        self.assertIn('===== apple/Prepare signing =====', text)
        self.assertIn('boom', text)
        self.assertIn('## step Prepare signing result: exit=7', text)

    def test_success_step_returns_zero(self):
        r = helper('run', '--stage', 'apple', '--step', 'ok', '--', 'true', log=self.log)
        self.assertEqual(r.returncode, 0)
        self.assertIn('result: exit=0', self.log.read_text())

    def test_missing_command_is_a_failed_step_not_a_crash(self):
        r = helper('run', '--stage', 'apple', '--step', 'nope', '--', '/nonexistent/cmd', log=self.log)
        self.assertEqual(r.returncode, 127)
        self.assertIn('exit=127', self.log.read_text())

    def test_summary_names_failed_step_exit_and_last_60_lines(self):
        helper('run', '--stage', 'apple', '--step', 'fine', '--', 'true', log=self.log)
        helper('run', '--stage', 'apple', '--step', 'Prepare signing', '--', 'bash', '-c',
               'for i in $(seq 1 100); do echo line$i; done; exit 3', log=self.log)
        helper('run', '--stage', 'apple', '--step', 'later', '--', 'bash', '-c', 'exit 4', log=self.log)
        self.assertEqual(helper('summary', '--stage', 'apple', log=self.log).returncode, 0)
        summary = self.log.read_text().split('## failure summary', 1)[1]
        self.assertIn('apple/Prepare signing: exit=3', summary)
        self.assertIn('apple/later: exit=4', summary)
        self.assertIn('line100', summary)
        self.assertIn('line41', summary)
        self.assertNotIn('line40\n', summary)
        self.assertNotIn('apple/fine', summary)

    def test_summary_without_failure_says_so(self):
        helper('summary', '--stage', 'maven', log=self.log)
        self.assertIn('no failed step recorded', self.log.read_text())

    def test_scrubber_over_the_whole_log_leaves_no_secret_in_sections_or_summary(self):
        helper('run', '--stage', 'apple', '--step', 'Prepare signing', '--', 'bash', '-c',
               'echo "token ' + SECRET + '"; exit 1', log=self.log)
        helper('summary', '--stage', 'apple', log=self.log)
        self.assertIn(SECRET, self.log.read_text())  # summary tail repeats it, as the scrubber must catch
        subprocess.run([sys.executable, str(SCRUB), str(self.log)], check=True, capture_output=True,
                       env={**os.environ, 'CI_SECRET_FIXTURE': SECRET})
        text = self.log.read_text()
        self.assertNotIn(SECRET, text)
        self.assertEqual(text.count('***'), 2)

    def test_summary_deletes_the_unscrubbed_records_file(self):
        helper('run', '--stage', 'apple', '--step', 's', '--', 'bash', '-c', 'echo ' + SECRET + '; exit 1', log=self.log)
        records = self.log.with_name(self.log.name + '.steps.jsonl')
        self.assertTrue(records.exists())
        helper('summary', '--stage', 'apple', log=self.log)
        self.assertFalse(records.exists())


class ApiStepsTests(unittest.TestCase):
    JOBS = {'jobs': [
        {'id': 11, 'name': 'execute (a)', 'status': 'in_progress',
         'steps': [{'name': 'x', 'conclusion': 'failure'}]},
        {'id': 22, 'name': 'execute (b)', 'status': 'in_progress',
         'steps': [{'name': 'y', 'conclusion': 'success'}, {'name': 'z', 'conclusion': 'failure'}]},
        {'id': 33, 'name': 'execute (c)', 'status': 'in_progress', 'steps': [{'name': 'w', 'conclusion': 'failure'}]},
    ]}

    def call(self, job_id, urlopen):
        sys.path.insert(0, str(ROOT / 'scripts/ci'))
        import ci_step_log
        with mock.patch.object(ci_step_log.urllib.request, 'urlopen', urlopen):
            return ci_step_log.api_steps('tok', 'o/r', '1', job_id)

    def test_matrix_selects_only_the_jobs_own_steps(self):
        def urlopen(request, timeout=0):
            self.assertIn('/actions/runs/1/jobs', request.full_url)
            return io.BytesIO(json.dumps(self.JOBS).encode())
        self.assertEqual(self.call('22', urlopen), [('y', 'success'), ('z', 'failure')])
        self.assertEqual(self.call('33', urlopen), [('w', 'failure')])

    def test_unknown_or_missing_job_id_yields_nothing_not_a_guess(self):
        urlopen = lambda request, timeout=0: io.BytesIO(json.dumps(self.JOBS).encode())
        self.assertEqual(self.call('99', urlopen), [])
        self.assertEqual(self.call('', urlopen), [])

    def test_api_error_returns_empty(self):
        def urlopen(request, timeout=0):
            raise OSError('boom')
        self.assertEqual(self.call('22', urlopen), [])


class WorkflowWiringTests(unittest.TestCase):
    def test_summary_runs_always_before_scrub_and_upload_in_each_job(self):
        for name, job in (('apple', 'execute'), ('android', 'ci'), ('maven', 'publish'),
                          ('apple-binary', 'publish'), ('apple-swiftpm', 'publish')):
            steps = yaml.safe_load((ROOT / f'.github/workflows/{name}.yml').read_text())['jobs'][job]['steps']
            names = [s.get('name') for s in steps]
            summary = steps[names.index('Write CI log failure summary')]
            self.assertEqual(summary['if'], '${{ always() }}', name)
            self.assertLess(names.index('Enable per-step CI log sections'), names.index('Write CI log failure summary'))
            self.assertLess(names.index('Write CI log failure summary'),
                            names.index('Scrub configured CI secrets from private log'), name)
            self.assertLess(names.index('Scrub configured CI secrets from private log'),
                            names.index('Start pushing the scrubbed CI log to Loki' if name == 'apple'
                                        else 'Upload CI log to S3'), name)

    ALLOWED_UNWRAPPED = {
        # the product lane steps write their own command output into $CI_LOG (run_logged) and checkpoint it
        'Run fixed Apple lane', 'Run fixed Android profile', 'Run fixed Maven publication profile',
        'Run fixed Apple binary publication profile',
        # appends to the log itself
        'Record native Apple dependency cache',
    }

    def jobs(self):
        for name, job in (('apple', 'execute'), ('android', 'ci'), ('maven', 'publish'),
                          ('apple-binary', 'publish'), ('apple-swiftpm', 'publish')):
            yield name, yaml.safe_load((ROOT / f'.github/workflows/{name}.yml').read_text())['jobs'][job]['steps']

    def test_every_run_step_before_the_summary_is_wrapped_or_allow_listed(self):
        for name, steps in self.jobs():
            names = [s.get('name') for s in steps]
            lo, hi = names.index('Enable per-step CI log sections'), names.index('Write CI log failure summary')
            wrapped = 0
            for step in steps[lo + 1:hi]:
                if 'run' not in step or step['name'] in self.ALLOWED_UNWRAPPED:
                    continue
                first = step['run'].lstrip().splitlines()[0]
                self.assertEqual(first, f'source "${{CI_STEP_LOG_SH}}" {name} "{step["name"]}"', (name, step['name']))
                wrapped += 1
            self.assertGreater(wrapped, 0, name)

    def test_shared_prelude_runs_the_step_script_under_the_wrapper_and_logs_the_failure(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / 'ci.log'
            log.write_text('')
            script = Path(td) / 'step.sh'
            script.write_text(f'source "${{CI_STEP_LOG_SH}}" apple "Prepare signing"\necho signing broke >&2\nexit 9\n')
            r = subprocess.run(['bash', '-e', '-o', 'pipefail', str(script)], capture_output=True, text=True,
                               env={**os.environ, 'CI_LOG': str(log), 'CI_STEP_LOG_PY': str(HELPER),
                                    'CI_STEP_LOG_SH': str(HELPER.with_suffix('.sh'))}, timeout=30)
            self.assertEqual(r.returncode, 9, r.stderr)
            text = log.read_text()
            self.assertIn('===== apple/Prepare signing =====', text)
            self.assertIn('signing broke', text)
            self.assertIn('exit=9', text)

    def test_summary_step_passes_the_jobs_own_id(self):
        for name, steps in self.jobs():
            step = next(s for s in steps if s.get('name') == 'Write CI log failure summary')
            self.assertEqual(step['with']['job_id'], '${{ job.check_run_id }}', name)

    def test_actions_expose_the_helper(self):
        for action in ('ci-step-log', 'ci-failure-summary'):
            text = (ROOT / f'actions/{action}/action.yml').read_text()
            self.assertIn('ci_step_log', text)
            self.assertTrue(yaml.safe_load(text)['runs']['using'] == 'composite')


if __name__ == '__main__':
    unittest.main()
