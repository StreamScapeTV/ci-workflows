from pathlib import Path
import unittest
import os
import subprocess
import sys
import tempfile
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/apple.yml"
DISPATCH = ROOT / ".github/workflows/central-ci-dispatch.yml"

class AppleWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.dispatch = yaml.safe_load(DISPATCH.read_text())
        cls.source = WORKFLOW.read_text()
        cls.plan_steps = {s.get("name"): s for s in cls.workflow["jobs"]["plan"]["steps"] if s.get("name")}
        cls.execute_steps = {s.get("name"): s for s in cls.workflow["jobs"]["execute"]["steps"] if s.get("name")}

    def test_validation_surface_keeps_only_authorized_release(self) -> None:
        inputs = self.workflow["on"]["workflow_call"]["inputs"]
        self.assertNotIn("test_platform", inputs)
        self.assertNotIn("native_component", inputs)
        plan = self.plan_steps["Resolve fixed Apple execution lanes"]["run"]
        self.assertIn("testflight)", plan)
        self.assertNotIn("screenshot-review", self.source)
        for retired in (
            "candidate)", "targeted-tests", "native-component", "release-build", "swift-package",
            "simulator)", "macos-test", "ios-targeted", "tvos-targeted",
        ):
            self.assertNotIn(retired, self.source)

    def test_retired_candidate_is_rejected_before_execution(self) -> None:
        plan = self.plan_steps["Resolve fixed Apple execution lanes"]["run"]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs"
            result = subprocess.run(
                ["bash", "-c", plan], capture_output=True, text=True,
                env={**os.environ, "TEST_PROFILE": "candidate", "SOURCE_IS_TAG": "false",
                     "RELEASE_VERSION": "", "BUILD_NUMBER": "", "GITHUB_OUTPUT": str(output)},
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("Unsupported retained Apple test_profile", result.stderr)
            self.assertFalse(output.exists())
        self.assertNotIn("test_selectors", self.workflow["on"]["workflow_call"]["inputs"])
        commands = self.execute_steps["Run fixed Apple lane"]["run"]
        for retired in ("macos-candidate-tests", "ios-build)", "tvos-build)", "candidate_test_args"):
            self.assertNotIn(retired, commands)

    def test_helper_isolation_preserves_real_product_cleanliness(self):
        isolation = '\n'.join(l for l in self.execute_steps['Isolate Central Apple helpers from product source']['run'].splitlines() if 'CI_STEP_LOG_SH' not in l)
        command = self.execute_steps['Run fixed Apple lane']['run']
        guard = 'test -z "$(git status --porcelain --untracked-files=normal)"'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            product = root / 'product'; product.mkdir()
            runner = root / 'runner'; runner.mkdir()
            subprocess.run(['git', 'init', '-q', str(product)], check=True)
            (product / 'tracked').write_text('original')
            subprocess.run(['git', 'add', '.'], cwd=product, check=True)
            subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                            'commit', '-qm', 'fixture'], cwd=product, check=True)
            helpers = product / 'central-ci'; helpers.mkdir()
            (helpers / 'helper').write_text('central')
            env = {**os.environ, 'GITHUB_WORKSPACE': str(product), 'RUNNER_TEMP': str(runner),
                   'GITHUB_ENV': str(root / 'env')}
            before = subprocess.run(['bash', '-c', guard], cwd=product, env=env, capture_output=True)
            self.assertNotEqual(before.returncode, 0)
            subprocess.run(['bash', '-e', '-c', isolation], cwd=product, env=env, check=True)
            clean = subprocess.run(['bash', '-c', guard], cwd=product, env=env, capture_output=True)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertTrue(Path((root / 'env').read_text().strip().split('=', 1)[1], 'helper').is_file())
            for kind in ('untracked', 'modified', 'symlink'):
                with self.subTest(kind=kind):
                    dirty = product / ('tracked' if kind == 'modified' else 'dirty')
                    if kind == 'symlink':
                        dirty.symlink_to(runner)
                    else:
                        dirty.write_text('dirty')
                    result = subprocess.run(['bash', '-c', guard], cwd=product, env=env, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    if kind == 'modified':
                        dirty.write_text('original')
                    else:
                        dirty.unlink()

    def test_testflight_remains_separately_authorized_release(self) -> None:
        job = self.dispatch["jobs"]["apple_release"]
        self.assertIn("release.apple", job["if"])
        self.assertIn("testflight", job["if"])
        self.assertEqual(job["with"]["test_profile"], "testflight")
        self.assertFalse(job["concurrency"]["cancel-in-progress"])
        plan = self.plan_steps["Resolve fixed Apple execution lanes"]["run"]
        self.assertIn('"lane":"testflight"', plan)
        run = self.execute_steps["Run fixed Apple lane"]["run"]
        self.assertIn("run-apple-testflight.sh", run)
        self.assertIn("CI_APPLE_TESTFLIGHT_BUILD_NUMBER", run)
        self.assertIn("Clean TestFlight credential and release state", self.execute_steps)
        secrets = self.workflow["on"]["workflow_call"]["secrets"]
        self.assertIn("APPLE_DISTRIBUTION_P12_BASE64", secrets)
        self.assertIn("APPLE_DISTRIBUTION_P12_PASSWORD", secrets)
        setup = self.execute_steps["Prepare ephemeral Apple Distribution signing identity"]
        self.assertIn("inputs.test_profile == 'testflight'", setup["if"])
        self.assertIn("distribution-setup", setup["run"])
        cleanup = self.execute_steps["Restore and delete ephemeral Apple Distribution signing identity"]
        self.assertIn("always()", cleanup["if"])
        self.assertIn("distribution-cleanup", cleanup["run"])

    def test_media_helper_step_runs_only_for_a_source_that_ships_the_helper(self) -> None:
        # The product resolves the Media package remotely and has no bootstrap helper (ci-workflows #1227).
        step = self.execute_steps["Materialize fixed Streamscape Media Apple dependency"]
        self.assertIn("hashFiles('scripts/bootstrap-streamscape-media-binary.sh') != ''", step["if"])
        self.assertNotIn("test_profile", step["if"])
        self.assertNotIn("testflight'", step["if"])  # nothing forces the step for a TestFlight run
        self.assertNotIn("Missing required Apple bootstrap helper", step["run"])
        self.assertNotIn("test -f \"${helper}\"", step["run"])

    def test_remote_media_package_gets_the_private_git_connection_and_native_netrc(self) -> None:
        names = [s.get("name") for s in self.workflow["jobs"]["execute"]["steps"]]
        connect = self.execute_steps["Connect to private Git service for Apple dependency materialization"]
        self.assertIn("inputs.repository || github.repository", connect["if"])
        prepare = self.execute_steps["Prepare private package credentials for native Xcode package resolution"]
        expose = self.execute_steps["Expose private package credentials to native Xcode package resolution"]
        helper_file = "hashFiles('scripts/bootstrap-streamscape-media-binary.sh')"
        materialize = self.execute_steps["Materialize fixed Streamscape Media Apple dependency"]
        for step in (prepare, expose):
            # gated to the product, TestFlight, and only when the retired helper is absent (never both with the helper step)
            self.assertIn("inputs.test_profile == 'testflight'", step["if"])
            self.assertIn("(inputs.repository || github.repository) ==", step["if"])
            self.assertIn(f"{helper_file} == ''", step["if"])
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("id", step)
        self.assertIn(f"{helper_file} != ''", materialize["if"])
        # the secrets live only in the step that writes the file; the helper runs without them
        self.assertEqual(prepare["env"], {
            "GITHUB_SOURCE_TOKEN": "${{ steps.source.outputs.token || github.token }}",
            "REGISTRY_USERNAME": "${{ secrets.FORGEJO_REGISTRY_USERNAME }}",
            "REGISTRY_READ_TOKEN": "${{ secrets.CIW_MAVEN_PACKAGE_READ_TOKEN }}",
        })
        self.assertIn("machine github.com", prepare["run"])
        self.assertIn("machine git.faruqi.dev", prepare["run"])
        self.assertNotIn("repository_macos_netrc.py", prepare["run"])
        self.assertNotIn("env", expose)
        self.assertNotIn("secrets.", expose["run"])
        self.assertIn("repository_macos_netrc.py\" install", expose["run"])
        order = [names.index(n) for n in (
            "Connect to private Git service for Apple dependency materialization",
            prepare["name"], expose["name"], "Run fixed Apple lane", "Clean TestFlight credential and release state")]
        self.assertEqual(order, sorted(order))

    def test_netrc_cleanup_always_removes_the_secret_copy_even_when_the_helper_fails(self) -> None:
        cleanup = self.execute_steps["Clean TestFlight credential and release state"]
        self.assertIn("always()", cleanup["if"])
        self.assertNotIn("continue-on-error", cleanup)
        run = cleanup["run"]
        helper = run.index("repository_macos_netrc.py\" cleanup || native_netrc_cleanup_status=$?")
        remove = run.index('rm -rf -- "${auth_root}"')
        self.assertLess(helper, remove)
        self.assertLess(remove, run.index('exit "${native_netrc_cleanup_status}"'))
        self.assertIn("native_netrc_cleanup_status=0", run)
        # run the block with a helper that fails: the directory is removed and the status is the helper's
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            central = root / "helpers/scripts/ci"
            central.mkdir(parents=True)
            (central / "repository_macos_netrc.py").write_text("import sys\nsys.exit(7)\n")
            temp = root / "temp"
            (temp / "central-registry-auth/home").mkdir(parents=True)
            (temp / "central-registry-auth/native-netrc.json").write_text("{}")
            (temp / "central-registry-auth/home/.netrc").write_text("secret")
            result = subprocess.run(["bash", "-c", run], env={**os.environ, "RUNNER_TEMP": str(temp),
                                    "CENTRAL_APPLE_HELPERS": str(root / "helpers")}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertFalse((temp / "central-registry-auth").exists())

if __name__ == "__main__":
    unittest.main()
