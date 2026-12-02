import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "repository_macos_netrc", ROOT / "scripts/ci/repository_macos_netrc.py"
)
netrc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(netrc)

NETRC = (
    "machine github.com\n  login x-access-token\n  password ghs_synthetic\n"
    "machine git.example.invalid\n  login reader\n  password registry_synthetic\n"
)


class MacosGitCredentialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def job(self, name):
        auth = self.root / name / "central-registry-auth"
        (auth / "home").mkdir(parents=True)
        source = auth / "home/.netrc"
        source.write_text(NETRC)
        source.chmod(0o600)
        env = self.root / name / "github_env"
        env.write_text("")
        return auth, env

    def env_of(self, path):
        return dict(line.split("=", 1) for line in path.read_text().splitlines())

    def use_home(self):
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        expand = mock.patch("os.path.expanduser", lambda p: str(self.home) + p[1:] if p.startswith("~") else p)
        expand.start()
        self.addCleanup(expand.stop)

    def test_git_uses_the_exported_environment_and_not_the_home(self):
        self.use_home()
        auth, env = self.job("a")
        netrc.install(auth, env)
        values = self.env_of(env)
        git_env = {k: v for k, v in values.items() if k.startswith("GIT_")}
        git_env.update({"HOME": str(self.home), "PATH": os.environ["PATH"]})

        def fill(host):
            return subprocess.run(["git", "credential", "fill"], env=git_env,
                                  input=f"protocol=https\nhost={host}\n\n",
                                  capture_output=True, text=True)

        ok = fill("github.com")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("username=x-access-token\n", ok.stdout)
        self.assertIn("password=ghs_synthetic\n", ok.stdout)
        other = fill("other.invalid")
        self.assertNotIn("password=ghs_synthetic", other.stdout)
        self.assertNotIn("registry_synthetic", other.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_install_exports_git_environment_and_never_touches_the_home(self):
        self.use_home()
        auth, env = self.job("a")
        netrc.install(auth, env)
        values = self.env_of(env)
        self.assertEqual(values["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(values["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(values["GIT_CONFIG_VALUE_0"], "")
        helper = Path(values["GIT_CONFIG_VALUE_1"])
        self.assertEqual(helper.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(self.home.iterdir()), [])
        out = subprocess.run([str(helper), "get"], input="protocol=https\nhost=github.com\n\n",
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "username=x-access-token\npassword=ghs_synthetic\n")
        for other in ("protocol=http\nhost=github.com\n\n", "protocol=https\nhost=other.invalid\n\n"):
            self.assertEqual(subprocess.run([str(helper), "get"], input=other,
                             capture_output=True, text=True).stdout, "")

    def test_two_jobs_on_one_runner_user_do_not_collide_and_clean_up_independently(self):
        self.use_home()
        a, env_a = self.job("a")
        b, env_b = self.job("b")
        netrc.install(a, env_a)
        netrc.install(b, env_b)
        self.assertNotEqual(self.env_of(env_a)["GIT_CONFIG_GLOBAL"], self.env_of(env_b)["GIT_CONFIG_GLOBAL"])
        netrc.cleanup(a)
        self.assertFalse((a / netrc.DIRECTORY).exists())
        self.assertTrue((b / netrc.DIRECTORY).exists())
        netrc.cleanup(b)
        self.assertFalse((b / netrc.DIRECTORY).exists())
        self.assertFalse(os.path.lexists(self.home / ".netrc"))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_cleanup_is_idempotent_and_recovers_an_interrupted_install(self):
        auth, env = self.job("a")
        netrc.cleanup(auth)
        original = Path.write_text

        def failing(path, data, *args, **kwargs):
            if path.name == "git-credential-job":
                raise KeyboardInterrupt()
            return original(path, data, *args, **kwargs)

        Path.write_text = failing
        try:
            with self.assertRaises(KeyboardInterrupt):
                netrc.install(auth, env)
        finally:
            Path.write_text = original
        self.assertTrue((auth / netrc.DIRECTORY / "credentials").exists())
        netrc.cleanup(auth)
        netrc.cleanup(auth)
        self.assertFalse((auth / netrc.DIRECTORY).exists())
        self.assertFalse((auth / netrc.MARKER).exists())
        self.assertEqual(env.read_text(), "")

    def test_public_or_empty_credentials_are_refused(self):
        auth, env = self.job("a")
        (auth / "home/.netrc").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private regular file"):
            netrc.install(auth, env)
        (auth / "home/.netrc").chmod(0o600)
        (auth / "home/.netrc").write_text("")
        with self.assertRaisesRegex(ValueError, "no credential"):
            netrc.install(auth, env)
        self.assertFalse((auth / netrc.DIRECTORY).exists())

    def test_cleanup_refuses_a_foreign_marker(self):
        auth, _ = self.job("a")
        (auth / netrc.MARKER).write_text(str(self.home))
        with self.assertRaisesRegex(ValueError, "invalid"):
            netrc.cleanup(auth)
        self.assertTrue(self.home.exists())


if __name__ == "__main__":
    unittest.main()
