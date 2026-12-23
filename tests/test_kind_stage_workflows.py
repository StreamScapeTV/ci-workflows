"""One workflow per project kind and stage, each a thin wrapper around one shell script (docs/convention-ci.md)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
KINDS = {"flutter": ("lint", "build", "test", "ui-test", "quality", "release"),
         "xcode": ("lint", "build", "test", "ui-test", "quality", "release"),
         "swiftpm": ("lint", "build", "test", "quality"), "gradle": ("lint", "build", "test", "ui-test", "quality", "release"),
         "node": ("lint", "build", "test", "quality", "release"), "python": ("lint", "build", "test", "quality", "release"),
         "dotnet": ("lint", "build", "test", "quality", "release")}
OCI = ("node", "python", "dotnet")


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class KindStageWorkflowTests(unittest.TestCase):
    def test_every_kind_stage_workflow_calls_its_one_script(self):
        for kind, stages in KINDS.items():
            for stage in stages:
                with self.subTest(workflow=f"{kind}-{stage}"):
                    document = load(WORKFLOWS / f"{kind}-{stage}.yml")
                    self.assertIn("inputs.request_id", document["run-name"])
                    self.assertEqual(set(document.get("on") or document[True]), {"workflow_dispatch"})
                    job = document["jobs"]["ci"]
                    self.assertEqual(job["name"], kind)  # never an operation name
                    if stage == "release" and kind in OCI:
                        self.assertEqual(job["uses"], "./.github/workflows/ci-oci-release-stage.yml")
                        self.assertIn("options).version", job["with"]["version"])
                        continue
                    if stage == "release":
                        self.assertEqual(job["uses"], "./.github/workflows/ci-kind-release.yml")
                    else:
                        self.assertEqual(job["uses"], "./.github/workflows/ci-kind-stage.yml")
                        self.assertEqual(job["with"]["stage"], stage)
                    self.assertEqual(job["with"]["kind"], kind)
                    script = ROOT / "scripts/ci" / kind / f"{stage}.sh"
                    self.assertTrue(script.is_file() and os.access(script, os.X_OK), script)

    def test_the_stage_job_carries_every_marker_the_broker_reads(self):
        names = [s.get("name", "") for s in load(WORKFLOWS / "ci-kind-stage.yml")["jobs"]["stage"]["steps"]]
        for stage in ("lint", "build", "test", "ui-test", "quality"):
            for state in ("requested", "passed", "failed", "skipped"):
                self.assertIn(f"stage {stage} {state}", names)
        release = load(WORKFLOWS / "ci-kind-release.yml")["jobs"]
        self.assertIn("stage release requested", [s.get("name") for s in release["build"]["steps"]])
        self.assertEqual({"stage release passed", "stage release failed"} - {s.get("name") for s in release["publish"]["steps"]}, set())

    def test_the_quality_stage_uploads_its_results_before_the_source_is_removed(self):
        steps = load(WORKFLOWS / "ci-kind-stage.yml")["jobs"]["stage"]["steps"]
        names = [s.get("name", "") for s in steps]
        upload = steps[names.index("Upload the quality results")]
        self.assertIn("upload-artifact@", upload["uses"])
        self.assertEqual(upload["with"]["path"], "source/.quality/")
        self.assertIn("always()", upload["if"])
        self.assertLess(names.index("Upload the quality results"), names.index("Remove credentials, source and the stage log"))
        action = (ROOT / "actions/ci-run-script/action.yml").read_text()
        self.assertIn("ui-test|quality|release", action)

    def test_release_builds_once_and_publishes_that_file(self):
        jobs = load(WORKFLOWS / "ci-kind-release.yml")["jobs"]
        build = [s.get("uses", "") + s.get("run", "") for s in jobs["build"]["steps"]]
        publish = [s.get("uses", "") + s.get("run", "") for s in jobs["publish"]["steps"]]
        self.assertTrue(any("upload-artifact" in s for s in build))
        self.assertTrue(any("download-artifact" in s for s in publish))
        self.assertFalse(any("ci-run-script" in s for s in publish), "the publish job never builds")
        for steps in (build, publish):
            self.assertTrue(any("check-unpublished.sh" in s for s in steps))

    def test_scripts_are_valid_bash_and_short(self):
        scripts = sorted((ROOT / "scripts/ci").glob("*/*.sh"))
        self.assertTrue(scripts)
        for script in scripts:
            subprocess.run(["bash", "-n", str(script)], check=True)
            if script.parent.name != "publish":
                body = [l for l in script.read_text().splitlines() if l.strip() and not l.startswith("#")]
                # flutter/release.sh has one line per target (six) besides its few shared lines
                self.assertLessEqual(len(body), 12 if script.relative_to(ROOT).as_posix() == "scripts/ci/flutter/release.sh" else 11, script)
        if shutil.which("shellcheck"):
            subprocess.run(["shellcheck", "-S", "warning", *map(str, scripts)], check=True)


class NeverPublishTwiceTests(unittest.TestCase):
    def run_check(self, existing: set, allow_tag: str = ""):
        fake = Path(tempfile.mkdtemp())
        # a fake curl: 200 for the paths in EXISTING, else 404
        (fake / "curl").write_text('#!/bin/sh\nfor a; do last="$a"; done\n'
                                   'case " $EXISTING " in *" ${last##*/repos/o/r/} "*) printf 200;; *) printf 404;; esac\n')
        (fake / "curl").chmod(0o755)
        env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", GH_TOKEN="t", REPOSITORY="o/r", VERSION="1.2.0",
                   ALLOW_TAG=allow_tag, EXISTING=" ".join(existing))
        return subprocess.run(["bash", str(ROOT / "scripts/ci/publish/check-unpublished.sh")], env=env,
                              capture_output=True, text=True)

    def test_an_existing_github_release_or_tag_refuses_the_version(self):
        self.assertEqual(self.run_check(set()).returncode, 0)
        self.assertEqual(self.run_check({"releases/tags/v1.2.0"}).returncode, 1)
        self.assertEqual(self.run_check({"git/ref/tags/1.2.0"}).returncode, 1)
        # a release started from its own tag: that tag may exist, its GitHub release may not
        self.assertEqual(self.run_check({"git/ref/tags/1.2.0"}, allow_tag="1.2.0").returncode, 0)
        self.assertEqual(self.run_check({"git/ref/tags/1.2.0", "releases/tags/1.2.0"}, allow_tag="1.2.0").returncode, 1)


class OciDefaultsTests(unittest.TestCase):
    def test_a_root_dockerfile_and_one_chart_need_no_release_json(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts/ci"))
        import ci_release
        source = Path(tempfile.mkdtemp())
        (source / "charts/api").mkdir(parents=True)
        (source / "Dockerfile").write_text("FROM scratch\n")
        (source / "charts/api/Chart.yaml").write_text("name: api\n")
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run(["git", "add", "."], cwd=source, check=True)
        self.assertEqual(ci_release.default_declaration(source)["artifacts"], [
            {"image": "api", "chart": "api", "chart_path": "charts/api", "dockerfile": "Dockerfile", "context": "."}])


if __name__ == "__main__":
    unittest.main()
