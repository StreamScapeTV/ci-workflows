"""Shared release steps (docs/convention-ci.md step 7): build once into OUT/dist, publish that file, never twice."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "tests"))
import ci_publish  # noqa: E402
import ci_release  # noqa: E402
from test_ci_run import ci_run, repo, tools  # noqa: E402


def with_origin(source: Path, tags=()) -> Path:
    """Commit the source and give it an origin that has the given tags."""
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], cwd=source, check=True)
    origin = Path(tempfile.mkdtemp()) / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(origin)], check=True)
    for tag in tags:
        subprocess.run(["git", "-C", str(origin), "tag", tag], check=True)
    subprocess.run(["git", "-C", str(source), "remote", "add", "origin", str(origin)], check=True)
    return source


ANDROID = {"gradlew": "", "settings.gradle": "", "app/build.gradle": "plugins { id 'com.android.application' }\n"}
BUNDLE = 'bundleRelease) mkdir -p app/build/outputs/bundle/release; echo aab > app/build/outputs/bundle/release/app-release.aab;;'


class NeverTwiceTests(unittest.TestCase):
    def setUp(self):
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "CI_SECRET_SOURCE_TOKEN", "CI_REF", "CI_IS_TAG"):
            os.environ.pop(name, None)

    def test_an_existing_tag_or_github_release_refuses_the_version(self):
        os.environ["GH_TOKEN"] = "t"
        try:
            for existing, expected in (({"git/ref/tags/v1.2.0"}, "tag v1.2.0"),
                                       ({"releases/tags/1.2.0"}, "GitHub release 1.2.0"), (set(), "")):
                found = ci_publish.published("1.2.0", "StreamScapeTV/example-app", exists=lambda r, p, t: p in existing)
                self.assertEqual(found, expected)
            # the tag a tag-pushed release is built from may exist; its GitHub release may not
            self.assertEqual(ci_publish.published("1.2.0", "StreamScapeTV/example-app", allow_tag="1.2.0",
                                                  exists=lambda r, p, t: p == "git/ref/tags/1.2.0"), "")
        finally:
            del os.environ["GH_TOKEN"]

    def test_a_release_of_a_published_version_fails_before_anything_is_built(self):
        source = with_origin(repo(ANDROID, executable=("gradlew",)), tags=("1.2.0",))
        bin_dir, calls = tools()
        done, results, _out, seen = ci_run("release", source, bin_dir, calls, "--skip", "build,test,ui-test",
                                           "--no-publish", "--options", json.dumps({"version": "1.2.0"}))
        self.assertEqual(results["release"], "failed")
        self.assertIn("already published (tag 1.2.0)", done.stdout)
        self.assertEqual(seen, [])


class BuildOnceThenPublishTests(unittest.TestCase):
    def test_the_release_build_writes_dist_and_the_publish_uses_it_without_building(self):
        source = with_origin(repo(ANDROID, executable=("gradlew",)))
        (source / "gradlew").write_text("#!/bin/sh\necho \"gradlew $*\" >> \"$CALLS\"\ncase \"$1\" in\n%s\nesac\n" % BUNDLE)
        bin_dir, calls = tools()
        options = json.dumps({"version": "2.0.0", "build_number": "42", "package_name": "tv.example"})
        done, results, out, seen = ci_run("release", source, bin_dir, calls, "--skip", "build,test,ui-test",
                                          "--no-publish", "--options", options)
        self.assertEqual(results["release"], "passed", done.stdout)
        self.assertEqual(seen[0], "gradlew bundleRelease -PversionName=2.0.0 -PversionCode=42")
        document = json.loads((out / "dist/release.json").read_text())
        self.assertEqual((document["target"], document["files"], document["version"]), ("play", ["app-release.aab"], "2.0.0"))
        # the publish job: same OUT/dist, no build; without the Play credential it fails and says why
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", CALLS=str(calls))
        published = subprocess.run([sys.executable, str(ROOT / "scripts/ci/ci_run.py"), "release", "--publish-only",
                                    "--source", str(source), "--out", str(out), "--skip", "build,test,ui-test",
                                    "--options", options], env=env, capture_output=True, text=True)
        self.assertEqual(published.returncode, 1)
        self.assertIn("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", (out / "logs/stage-release.log").read_text())
        self.assertEqual([c for c in calls.read_text().splitlines() if c != "gradlew --stop"],
                         [c for c in seen if c != "gradlew --stop"])  # nothing was built again


class OciDefaultsTests(unittest.TestCase):
    def test_a_root_dockerfile_and_one_chart_need_no_release_json(self):
        source = repo({"Dockerfile": "FROM scratch\n", "charts/api/Chart.yaml": "name: api\n"})
        self.assertEqual(ci_release.default_declaration(source)["artifacts"],
                         [{"image": "api", "chart": "api", "chart_path": "charts/api", "dockerfile": "Dockerfile", "context": "."}])
        self.assertIsNone(ci_release.default_declaration(repo({"Dockerfile": "FROM scratch\n"})))


if __name__ == "__main__":
    unittest.main()
