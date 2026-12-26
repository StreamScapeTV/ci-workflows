"""ci-pipeline.yml: the generic pipeline job of one kind (Agent State NS-51.1, NS-51.2, NS-51.4, NS-51.8).

Owner decision, 23 Dec 2026 (ASS#837): a pipeline has the stages lint, build, test and release only (no ui-test), and a failed
lint stops nothing: build, test and release run, and the job is failed at its end naming lint.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci-pipeline.yml"
OPS = ("lint", "build", "test", "release")
# The secrets the setup, the registries and the log streams read; every other secret is a release credential.
SETUP_SECRETS = {"SOURCE_APP_ID", "SOURCE_APP_PRIVATE_KEY", "TS_OAUTH_CLIENT_ID", "TS_OAUTH_SECRET",
                 "FORGEJO_REGISTRY_USERNAME", "CIW_MAVEN_PACKAGE_READ_TOKEN"}
# The test stage and its log shipper read this one too (owner, 24 Dec 2026).
TEST_SECRETS = {"DIRECTUS_LICENSE_KEY"}
STAGE_STEPS = ("Start lint in the background", "Run build", "Run test", "Wait for lint")

sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_pipeline_plan  # noqa: E402


def load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def steps() -> list:
    return load()["jobs"]["pipeline"]["steps"]


def names() -> list:
    return [step["name"] for step in steps()]


def secrets_in(value) -> set:
    """The secrets named: secrets.NAME, and the default of secrets[<what ci.yaml maps> || 'NAME']."""
    text = json.dumps(value)
    looked_up = re.findall(r"secrets\[([^\]]*)\]", text)
    defaults = {re.findall(r"'([A-Z0-9_]+)'", inside)[-1] for inside in looked_up}
    return set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) | defaults


class WorkflowStructure(unittest.TestCase):
    def test_one_generic_workflow_one_job_one_runner(self):
        document = load()
        triggers = document.get("on") or document[True]
        self.assertEqual(set(triggers), {"workflow_dispatch", "workflow_call"})
        self.assertEqual(list(document["jobs"]), ["pipeline"])
        job = document["jobs"]["pipeline"]
        self.assertEqual(job["runs-on"], "${{ fromJSON(inputs.options).runner_label }}")
        self.assertNotIn("needs", job)
        self.assertNotIn("strategy", job)
        self.assertEqual(job["name"], "${{ inputs.kind }}")  # never an operation name: ci-broker reads the steps
        self.assertIn("inputs.request_id", document["run-name"])
        self.assertEqual(job["timeout-minutes"], 180)

    def test_inputs_are_the_same_for_dispatch_and_call(self):
        triggers = load().get("on") or load()[True]
        dispatch, call = triggers["workflow_dispatch"]["inputs"], triggers["workflow_call"]["inputs"]
        self.assertEqual(dispatch, call)
        self.assertLessEqual(len(dispatch), 10)  # GitHub's limit of dispatch inputs
        for name in ("request_id", "repository", "ref", "is_tag", "kind", "stages"):
            self.assertTrue(dispatch[name]["required"], name)
        self.assertEqual(dispatch["options"]["default"], "{}")

    def test_the_stage_steps_ci_broker_reads(self):
        found = names()
        for op in OPS:
            self.assertEqual(found.count(f"stage {op} requested"), 1)
            for state in ("passed", "failed", "skipped"):
                self.assertEqual(found.count(f"stage {op} {state}"), 1, f"stage {op} {state}")
        self.assertEqual(found[:4], [f"stage {op} requested" for op in OPS])  # first, before anything is set up
        self.assertEqual(len([n for n in found if n.startswith("stage ")]), 16)
        self.assertFalse([n for n in found if "ui-test" in n], "a pipeline has no ui-test stage")

    def test_every_stage_has_its_own_log_stream_started_and_stopped(self):
        by_name = {step["name"]: step for step in steps()}
        for op in OPS:
            start, stop = by_name[f"Start live log stream to Loki ({op})"], by_name[f"Stop live log stream and flush the rest ({op})"]
            self.assertEqual(start["with"]["stage"], op)
            self.assertEqual(stop["with"]["stage"], op)
            self.assertIn(f"stage-{op}.log", start["with"]["log_path"])
            self.assertIn("always()", stop["if"])
            self.assertLess(names().index(start["name"]), names().index("Start lint in the background"))

    def test_lint_runs_beside_the_build_and_the_rest_in_order(self):
        order = names()
        start, build, test, wait = (order.index(n) for n in ("Start lint in the background", "Run build", "Run test", "Wait for lint"))
        self.assertLess(start, build)  # lint is started before the build and does not block it
        self.assertLess(build, test)
        self.assertLess(test, wait)  # lint is waited for after the stages that run beside it
        by_name = {step["name"]: step for step in steps()}
        self.assertIn("ci_pipeline_stage.sh start lint", by_name["Start lint in the background"]["run"])
        for op in ("build", "test"):
            self.assertIn(f"ci_pipeline_stage.sh run {op}", by_name[f"Run {op}"]["run"])
        self.assertIn("ci_pipeline_stage.sh wait lint", by_name["Wait for lint"]["run"])
        published = order.index("Release: publish the built file")
        self.assertLess(wait, published, "the release publishes after build, test and lint")
        for before in ("Release: refuse an already published version", "Release: check the secrets ci.yaml names"):
            self.assertLess(order.index(before), start, "checked before anything is built")
        # an image release builds before the tests (NS-51.8); what publishes comes after them
        publish = [i for i, n in enumerate(order) if n.startswith("Release: publish")]
        self.assertTrue(publish and min(publish) > test, "publishing comes after build and test")

    def test_the_gates_of_the_order(self):
        by_name = {step["name"]: step["if"] for step in steps() if "if" in step}
        for gated in ("Run test", "Release: publish the built file"):  # a used version or a missing secret
            self.assertIn("steps.release_guard.outcome != 'failure'", by_name[gated], gated)
            self.assertIn("steps.release_secrets.outcome != 'failure'", by_name[gated], gated)
        # the build of an app does not run either; an image release's build step runs and says failed (NS-51.8)
        self.assertIn("(!(steps.release_secrets.outcome == 'failure' || steps.release_guard.outcome == 'failure') || contains(", by_name["Run build"])
        self.assertIn("steps.build.outputs.result != 'failed'", by_name["Run test"])
        # a signing identity that could not be removed: no test and no publishing
        for gated in ("Run test", "Release: publish the built file", "Release: publish the file of the project's own release script"):
            self.assertIn("steps.release_apple_cleanup.outcome != 'failure'", by_name[gated], gated)
        # the image push waits for the second look for a published version
        self.assertIn("steps.release_guard_push.outcome != 'failure'", by_name["Release: publish immutable images and charts"])
        for upstream in ("build", "test"):
            self.assertIn(f"steps.{upstream}.outputs.result != 'failed'", by_name["Release: result"])
        # a failed lint stops neither build, test nor release
        for gated in ("Run build", "Run test", "Release: result", "Release: refuse an already published version",
                      "Release: publish the built file", "Release: build images and charts (no registry credential)"):
            self.assertNotIn("steps.lint", by_name[gated], gated)
        decide = [s for s in steps() if s["name"].startswith("Decide the job result")][0]
        self.assertIn("steps.outcome.outputs.ok == 'false'", decide["if"])
        self.assertEqual(names()[-1], "Remove credentials, source, the build and the stage logs")

    def test_release_credentials_reach_only_release_steps(self):
        document = load()
        self.assertEqual(secrets_in({k: v for k, v in document.items() if k not in ("jobs", "on", True)}), set())
        self.assertEqual(secrets_in(document["jobs"]["pipeline"].get("env", {})), set())
        release_only = set()
        for step in steps():
            used = secrets_in({k: v for k, v in step.items() if k != "name"}) - SETUP_SECRETS - TEST_SECRETS
            # The log shippers hold every value of the job to replace it (NS-37.12); no stage script gets them.
            # The build step of a release holds them too (NS-51.8), see the tests below.
            if used and step["name"] != "Run build" and not step["name"].startswith("Start live log stream"):
                self.assertTrue(step["name"].startswith("Release"), f"{step['name']} uses {used}")
                release_only |= used
        self.assertTrue({"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "FORGEJO_REGISTRY_TOKEN", "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64",
                         "APP_STORE_CONNECT_API_KEY_P8_BASE64"} <= release_only)
        for step in steps():
            if step["name"] in STAGE_STEPS and step["name"] != "Run build":
                self.assertFalse(secrets_in(step) - TEST_SECRETS, step["name"])

    def test_the_build_step_holds_the_release_credentials_only_when_it_makes_the_release_file(self):
        by_name = {step["name"]: step for step in steps()}
        env = by_name["Run build"]["env"]
        self.assertEqual(env, by_name["Release: publish the built file"]["env"])  # one list
        for name, value in env.items():
            if "secrets[" in value:
                self.assertTrue(value.startswith("${{ env.RELEASE_KEYS == 'true' && "), name)
        # store credentials of xcode and gradle are for the upload, after the tests
        for name in ("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", "APP_STORE_CONNECT_API_KEY_P8_BASE64"):
            self.assertIn("env.RELEASE_UPLOAD == 'true' && ", env[name])
        plan = by_name["Release: tell where the release file is made"]["run"]
        self.assertIn("""if grep -qx 'at=build' <<< "${plan}"; then echo "RELEASE_KEYS=true\"""", plan)
        given = [n for n in names() if "RELEASE_KEYS=true" in by_name.get(n, {}).get("run", "")]
        self.assertEqual(given, ["Release: tell where the release file is made", "Release: give the release step its credentials"])
        self.assertLess(names().index("Run test"), names().index(given[1]))

    def test_the_build_steps_signing_identity_is_gone_before_the_tests(self):
        order = names()
        setup, build, remove, test = (order.index(n) for n in (
            "Release: prepare the Apple Distribution signing identity for the build step", "Run build",
            "Release: remove the signing identity of the build step", "Run test"))
        self.assertEqual([setup, build, remove], sorted([setup, build, remove]))
        self.assertLess(remove, test)
        run = steps()[remove]["run"]
        self.assertIn("distribution-cleanup", run)
        self.assertIn("CI_SIGNING_KEYCHAIN=\\nCI_SIGNING_KEYCHAIN_PASSWORD=", run)
        self.assertEqual(steps()[setup]["run"], steps()[order.index(
            "Release: prepare the ephemeral Apple Distribution signing identity")]["run"])

    def test_every_log_stream_gets_every_secret_a_step_of_the_job_gets(self):
        streams = [step for step in steps() if step["name"].startswith("Start live log stream")]
        self.assertEqual(len(streams), len(OPS))
        for step in streams:
            self.assertEqual(step["env"], streams[0]["env"], step["name"])
            self.assertTrue(all(name.startswith("CI_SECRET_") for name in step["env"]))
        # the ci.yaml check gets the word "set" in place of each value
        given = set().union(*(secrets_in(step) for step in steps()
                              if step not in streams and step["name"] != "Release: check the secrets ci.yaml names"))
        self.assertEqual(given - secrets_in(streams[0]["env"]), set())

    def test_only_the_web_target_gets_the_cloudflare_credentials(self):
        env = [s for s in steps() if s["name"] == "Release: publish the built file"][0]["env"]
        self.assertIn("env.FLUTTER_TARGET == 'web'", env["CLOUDFLARE_API_TOKEN"])
        declared = set(((load().get("on") or load()[True])["workflow_call"]["secrets"]))
        self.assertTrue({"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"} <= declared)

    def test_publishing_never_builds_again(self):
        by_name = {step["name"]: step for step in steps()}
        publish = by_name["Release: publish the file of the project's own release script"]
        self.assertIn("steps.release_plan.outputs.old == 'true'", publish["if"])
        self.assertNotIn("ci_pipeline_stage.sh", publish["run"])
        self.assertIn("release_build.outputs.result == 'passed'", publish["if"])
        self.assertFalse([s for s in steps() if "upload-artifact" in s.get("uses", "") or "download-artifact" in s.get("uses", "")])
        self.assertEqual(by_name["Release: publish immutable images and charts"]["with"]["phase"], "publish")

    def test_the_stage_scripts_are_the_projects_own_or_the_shared_ones(self):
        script = (ROOT / "scripts/ci/ci_pipeline_stage.sh").read_text()
        self.assertIn(".ci/${stage}.sh", script)
        self.assertIn("scripts/ci/${KIND}/${stage}.sh", script)

    @unittest.skipUnless(shutil.which("actionlint"), "actionlint not installed")
    def test_actionlint_clean(self):
        subprocess.run(["actionlint", "-shellcheck=", str(WORKFLOW)], check=True)


# ---- the order of the stages, evaluated from the `if` of the steps


def evaluate(condition: str, stages: list, results: dict) -> bool:
    text = condition.replace("${{", "").replace("}}", "").strip()
    text = re.sub(r"contains\(fromJSON\(inputs\.stages\), '([a-z-]+)'\)", lambda m: repr(m.group(1) in stages), text)
    text = re.sub(r"steps\.(\w+)\.outputs\.result", lambda m: repr(results.get(m.group(1), "")), text)
    text = re.sub(r"steps\.\w+\.outcome", "''", text)  # no step before the release failed
    text = re.sub(r"contains\(fromJSON\('(\[[^']*\])'\), inputs\.kind\)", lambda m: repr('flutter' in m.group(1)), text)
    text = text.replace("!cancelled()", "True").replace("always()", "True").replace("&&", " and ").replace("||", " or ")
    text = re.sub(r"!(?!=)", " not ", text)
    return bool(eval(text, {"__builtins__": {}}))  # the subset the stage steps use: contains(), steps.X.outputs.result, ==, !=, &&


def simulate(stages: list, outcome: dict) -> tuple:
    """Run the stage steps in order with the exit result of each stage; return (verdicts, job failed, stages that ran)."""
    ids = {"Run build": ("build", "build"), "Run test": ("test", "test"), "Wait for lint": ("lint", "lint"),
           "Release: result": ("release_result", "release")}
    results: dict = {}
    ran: list = []
    verdicts: dict = {}
    for step in steps():
        name = step["name"]
        if name in ids and evaluate(step["if"], stages, results):
            results[ids[name][0]] = outcome[ids[name][1]]
            ran.append(ids[name][1])
        match = re.fullmatch(r"stage (\S+) (passed|failed|skipped)", name)
        if match and evaluate(step["if"], stages, results):
            verdicts[match.group(1)] = match.group(2)
    return verdicts, "failed" in verdicts.values(), ran


class OrderOfTheStages(unittest.TestCase):
    ALL = list(OPS)
    PASS = {op: "passed" for op in OPS}

    def test_everything_passes(self):
        verdicts, failed, ran = simulate(self.ALL, self.PASS)
        self.assertEqual(verdicts, {op: "passed" for op in OPS})
        self.assertFalse(failed)
        self.assertEqual(ran, ["build", "test", "lint", "release"])

    def test_a_failed_build_skips_test_and_release_while_lint_finishes(self):
        verdicts, failed, ran = simulate(self.ALL, dict(self.PASS, build="failed"))
        self.assertEqual(verdicts, {"lint": "passed", "build": "failed", "test": "skipped", "release": "skipped"})
        self.assertTrue(failed)
        self.assertEqual(ran, ["build", "lint"])

    def test_a_failed_lint_stops_nothing_and_fails_the_job_at_its_end(self):
        verdicts, failed, ran = simulate(self.ALL, dict(self.PASS, lint="failed"))
        self.assertEqual(verdicts, {"lint": "failed", "build": "passed", "test": "passed", "release": "passed"})
        self.assertTrue(failed)  # "Collect the pipeline result" names lint and the last step fails the job
        self.assertEqual(ran, ["build", "test", "lint", "release"])

    def test_a_failed_test_skips_the_release_and_lint_ends(self):
        verdicts, failed, _ = simulate(self.ALL, dict(self.PASS, test="failed"))
        self.assertEqual(verdicts, {"lint": "passed", "build": "passed", "test": "failed", "release": "skipped"})
        self.assertTrue(failed)

    def test_exit_78_is_skipped_and_counts_as_passed(self):
        verdicts, failed, ran = simulate(self.ALL, dict(self.PASS, build="skipped", lint="skipped"))
        self.assertEqual((verdicts["build"], verdicts["lint"]), ("skipped", "skipped"))
        self.assertEqual(ran, ["build", "test", "lint", "release"])
        self.assertFalse(failed)

    def test_a_test_request_and_a_target_pipeline_and_a_shared_lint_job(self):
        verdicts, failed, ran = simulate(["lint", "build", "test"], self.PASS)
        self.assertEqual((verdicts, failed, ran), ({"lint": "passed", "build": "passed", "test": "passed"}, False, ["build", "test", "lint"]))
        verdicts, failed, ran = simulate(["build", "test", "release"], self.PASS)  # one target's job: no lint
        self.assertEqual((verdicts, failed, ran), ({"build": "passed", "test": "passed", "release": "passed"}, False, ["build", "test", "release"]))
        verdicts, failed, ran = simulate(["lint"], dict(self.PASS, lint="failed"))
        self.assertEqual((verdicts, failed, ran), ({"lint": "failed"}, True, ["lint"]))

    def test_the_result_step_names_every_failed_stage(self):
        step = [s for s in steps() if s["name"] == "Collect the pipeline result"][0]
        env = dict(os.environ, **{k: "passed" for k in ("BUILD", "TEST", "RELEASE")}, LINT="failed")
        output = Path(tempfile.mkdtemp()) / "out"
        output.touch()
        done = subprocess.run(["bash", "-c", step["run"]], env=dict(env, GITHUB_OUTPUT=str(output)), capture_output=True, text=True)
        self.assertEqual(output.read_text().split(), ["failed=lint", "ok=false"])
        self.assertIn("lint", done.stderr)


class PinnedPython(unittest.TestCase):
    def test_a_python_job_sets_up_the_sources_python_version_before_any_stage(self):
        found = names()
        setup = steps()[found.index("Set up Python (source .python-version)")]
        self.assertEqual(setup["with"], {"python-version-file": "source/.python-version"})
        self.assertIn("inputs.kind == 'python'", setup["if"])
        self.assertIn("hashFiles('source/.python-version') != ''", setup["if"])
        self.assertLess(found.index(setup["name"]), found.index("Start lint in the background"))


class PlanChecks(unittest.TestCase):
    OPTIONS = json.dumps({"runner_label": "ubuntu-latest", "version": "1.2.3"})

    def test_valid_and_invalid_pipelines(self):
        bad = lambda kind, stages, options=self.OPTIONS: ci_pipeline_plan.check(kind, json.dumps(stages), options)  # noqa: E731
        self.assertEqual(bad("node", ["lint", "build", "test"]), [])
        self.assertEqual(bad("flutter", ["build", "test", "release"]), [])  # one target's job, no lint
        self.assertEqual(bad("xcode", list(OPS)), [])
        self.assertTrue(bad("xcode", ["lint", "build", "test", "ui-test"]))  # no ui-test in a pipeline
        self.assertTrue(bad("swiftpm", ["lint", "build", "test", "release"]))  # swiftpm has no release here
        self.assertTrue(bad("node", ["test", "build"]))  # order
        self.assertTrue(bad("node", ["build", "build"]))
        self.assertTrue(bad("node", []))
        self.assertTrue(bad("elixir", ["build"]))
        self.assertTrue(bad("node", ["quality"]))  # quality is never part of a pipeline
        self.assertTrue(bad("node", ["build", "release"], json.dumps({"runner_label": "x"})))  # a release needs its version
        self.assertTrue(bad("node", ["build"], "{}"))  # no runner label

    def test_the_command_line(self):
        run = lambda *a: subprocess.run([sys.executable, str(ROOT / "scripts/ci/ci_pipeline_plan.py"), *a], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run("check", "node", '["lint","build"]', self.OPTIONS).returncode, 0)
        refused = run("check", "node", '["release","build"]', self.OPTIONS)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("order", refused.stderr)


# ---- every step list Agent State can send (NS-51.1, NS-51.5, NS-51.9)


def pipelines(kind: str) -> set:
    """The step lists of one kind: the four fixed pipelines, each with any steps before its own last one switched off; the
    same without lint (one target's job); and the shared lint job. A request with arguments is one of the single steps."""
    has = ci_pipeline_plan.STAGES_OF_KIND[kind]
    found = set()
    for last in has:
        before = [stage for stage in has[:has.index(last)] if not (kind == "flutter" and last == "test" and stage == "build")]
        for off in range(2 ** len(before)):
            stages = tuple(stage for i, stage in enumerate(before) if not off >> i & 1) + (last,)
            found.add(stages)
            found.add(tuple(stage for stage in stages if stage != "lint") or stages)
    return found


class EveryStepList(unittest.TestCase):
    def test_the_lists_cover_the_cases_named_by_the_specification(self):
        flutter, node = pipelines("flutter"), pipelines("node")
        for stages in (("lint",), ("build",), ("test",), ("lint", "test"), ("build", "release"), ("lint", "build", "release"),
                       ("build", "test", "release"), ("release",)):
            self.assertIn(stages, flutter)
        self.assertLessEqual({("lint", "build", "test"), ("build", "test"), ("lint", "test")}, node)
        self.assertEqual({len(pipelines(kind)) for kind in ci_pipeline_plan.STAGES_OF_KIND}, {7, 13, 15})

    def test_every_list_of_every_kind_is_accepted_and_runs_exactly_its_steps(self):
        options = json.dumps({"runner_label": "ubuntu-latest", "version": "1.2.3"})
        for kind in ci_pipeline_plan.STAGES_OF_KIND:
            for stages in pipelines(kind):
                with self.subTest(kind=kind, stages=stages):
                    self.assertEqual(ci_pipeline_plan.check(kind, json.dumps(list(stages)), options), [])
                    verdicts, failed, ran = simulate(list(stages), {stage: "passed" for stage in OPS})
                    self.assertEqual(verdicts, {stage: "passed" for stage in stages})
                    self.assertEqual((sorted(ran), failed), (sorted(stages), False))

    def test_any_runner_label_agent_state_gives_is_taken(self):
        for label in ("ubuntu-latest", "ubuntu-latest-xl", "xcode-27", "macos-latest", "windows-latest"):
            options = json.dumps({"runner_label": label, "product_target": "windows"})
            self.assertEqual(ci_pipeline_plan.check("flutter", '["build"]', options), [], label)

    def test_the_stage_scripts_get_the_same_options_as_in_a_single_stage_job(self):
        action = yaml.safe_load((ROOT / "actions/ci-run-script/action.yml").read_text())["runs"]["steps"][0]["env"]
        exported = [s for s in steps() if s["name"] == "Export the options as the environment of the stage scripts"][0]["env"]
        for name, value in action.items():
            if name.startswith("CI_"):
                self.assertEqual(exported[name], value, name)

    def test_the_xcode_cache_is_left_alone_by_a_lint_job(self):
        condition = [s for s in steps() if s["name"] == "Restore the Xcode compilation cache"][0]["if"]
        condition = condition.replace("inputs.kind", "'xcode'")
        self.assertFalse(evaluate(condition, ["lint"], {}))
        for stages in (["build"], ["lint", "test"], ["release"]):
            self.assertTrue(evaluate(condition, stages, {}), stages)


class ReleaseAfterAllTheOtherSteps(unittest.TestCase):
    def test_the_version_check_uses_a_token_made_at_release_time_and_runs_again_before_the_upload(self):
        by_name = {step["name"]: step for step in steps()}
        order = names()
        token = "Release: prepare a fresh read-only token for the published-version check"
        guard = by_name["Release: refuse an already published version"]
        publish = by_name["Release: publish the file of the project's own release script"]
        self.assertLess(order.index(token), order.index(guard["name"]))
        self.assertEqual(guard["env"]["GH_TOKEN"], "${{ steps.release_token.outputs.token }}")
        # the build and the tests take long: a new token for the look right before the upload
        again = order.index("Release: prepare a fresh token for the check right before the upload")
        self.assertLess(order.index("Run test"), again)
        self.assertLess(again, order.index("Release: publish the built file"))
        self.assertEqual(publish["env"]["GH_TOKEN"], "${{ steps.upload_token.outputs.token }}")
        self.assertLess(publish["run"].index("check-unpublished.sh"), publish["run"].index("publish/${TARGET}.sh"))
        # images: the same second look right before the push
        second = by_name["Release: refuse an already published version again before the image push"]
        self.assertEqual(second["env"]["GH_TOKEN"], "${{ steps.upload_token.outputs.token }}")
        self.assertLess(again, order.index(second["name"]))
        self.assertLess(order.index(second["name"]), order.index("Release: publish immutable images and charts"))

    def test_the_image_is_built_from_the_tree_as_checked_out(self):
        by_name = {step["name"]: step for step in steps()}
        clean = by_name["Release: clean the source tree for the image build"]
        images = by_name["Release: build images and charts in the release step"]
        self.assertLess(names().index("Wait for lint"), names().index(clean["name"]))  # nothing else still reads the tree
        self.assertLess(names().index(clean["name"]), names().index(images["name"]))
        self.assertIn("steps.release_clean.outcome != 'failure'", images["if"])
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        source = tmp / "source"
        source.mkdir()
        git(source, "init", "-q")
        (source / "package-lock.json").write_text("{}")
        (source / ".gitignore").write_text("node_modules/\n")
        git(source, "add", ".")
        git(source, "commit", "-qm", "one")
        (source / "package-lock.json").write_text("changed by the build")
        for left in ("node_modules/a", ".venv/b", "dist/c"):
            (source / left).parent.mkdir()
            (source / left).write_text("x")
        subprocess.run(["bash", "-c", clean["run"]], cwd=tmp, check=True)
        self.assertEqual(sorted(p.name for p in source.iterdir()), [".git", ".gitignore", "package-lock.json"])
        self.assertEqual((source / "package-lock.json").read_text(), "{}")


# ---- the stage runner and the scripts that share work


def git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


class StageRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "source").mkdir()
        git(self.tmp / "source", "init", "-q")
        self.events = self.tmp / "events"
        self.output = self.tmp / "output"
        self.output.touch()
        self.script_dir = self.tmp / "central-ci/scripts/ci/node"
        self.script_dir.mkdir(parents=True)
        for name in ("report_lines.py", "report_readers.py", "quality_runs.py", "quality_sarif.py", "ci_yaml.py", "ci_yaml_names.py", "ci_yaml_xcode.py", "release_artifact.py"):
            shutil.copy(ROOT / "scripts/ci" / name, self.script_dir.parent / name)

    def stage_script(self, stage: str, body: str, directory: Path | None = None) -> None:
        path = (directory or self.script_dir) / f"{stage}.sh"
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)

    def runner(self, mode: str, stage: str, **extra) -> subprocess.CompletedProcess:
        env = dict(os.environ, KIND="node", RUNNER_TEMP=str(self.tmp / "tmp"), GITHUB_WORKSPACE=str(self.tmp), GITHUB_OUTPUT=str(self.output),
                   EVENTS=str(self.events), **extra)
        return subprocess.run(["bash", str(ROOT / "scripts/ci/ci_pipeline_stage.sh"), mode, stage], env=env, capture_output=True, text=True)

    def result(self) -> str:
        return [line for line in self.output.read_text().splitlines() if line.startswith("result=")][-1]

    def test_lint_build_and_test_get_a_report_file_of_their_own_and_a_release_none(self):
        for stage in OPS:
            with self.subTest(stage=stage):
                self.stage_script(stage, 'echo "${CI_REPORT_FILE:-none} ${CI_REPORT_TOOL}" >> "${EVENTS}"\n'
                                         'test -z "${CI_REPORT_FILE:-}" || "${CI_REPORT_TOOL}" line error "own finding"\n')
                self.events.write_text("")
                self.runner("run", stage, CI_REPORT_FILE="/from/outside")
                got, program = self.events.read_text().split()
                self.assertTrue(program.endswith("central-ci/scripts/ci/report_lines.py"), program)
                work = self.tmp / "tmp/ci-work"
                self.assertEqual(got, "none" if stage == "release" else str(work / f"report-{stage}.log"))

    def test_exit_codes_are_passed_skipped_failed_and_the_runner_always_exits_zero(self):
        for code, expected in ((0, "passed"), (78, "skipped"), (1, "failed"), (2, "failed")):
            self.stage_script("build", f'echo "tool output"; exit {code}\n')
            done = self.runner("run", "build")
            self.assertEqual(done.returncode, 0)
            self.assertEqual(self.result(), f"result={expected}")
            self.assertNotIn("tool output", done.stdout)  # tool output goes to the stage log only
            self.assertIn("tool output", (self.tmp / "tmp/ci-work/stage-build.log").read_text())

    def test_each_stage_has_its_own_log(self):
        for stage in ("lint", "build"):
            self.stage_script(stage, f'echo "from {stage}"\n')
            self.runner("run", stage)
        self.assertEqual((self.tmp / "tmp/ci-work/stage-lint.log").read_text().strip(), "from lint")
        self.assertEqual((self.tmp / "tmp/ci-work/stage-build.log").read_text().strip(), "from build")

    def test_lint_in_the_background_overlaps_the_build_and_is_waited_for(self):
        self.stage_script("lint", 'echo lint-start >> "${EVENTS}"; sleep 1.5; echo lint-end >> "${EVENTS}"\n')
        self.stage_script("build", 'echo build >> "${EVENTS}"\n')
        started = time.monotonic()
        self.assertEqual(self.runner("start", "lint").returncode, 0)
        self.assertLess(time.monotonic() - started, 1.0)  # returns at once
        time.sleep(0.4)
        self.runner("run", "build")
        self.assertEqual(self.result(), "result=passed")
        self.assertEqual(self.events.read_text().split(), ["lint-start", "build"])  # the build ran while lint was still running
        self.runner("wait", "lint")
        self.assertEqual(self.events.read_text().split(), ["lint-start", "build", "lint-end"])
        self.assertEqual(self.result(), "result=passed")

    def test_a_background_stage_that_failed_or_died_is_a_failed_stage(self):
        self.stage_script("lint", "exit 1\n")
        self.runner("start", "lint")
        self.runner("wait", "lint")
        self.assertEqual(self.result(), "result=failed")
        work = self.tmp / "tmp/ci-work"
        (work / "result-lint").unlink()
        (work / "pid-lint").write_text("999999")  # a process that is gone, with no result
        self.runner("wait", "lint")
        self.assertEqual(self.result(), "result=failed")

    def test_the_projects_own_tracked_executable_overrides_the_shared_script(self):
        self.stage_script("test", 'echo shared >> "${EVENTS}"\n')
        own = self.tmp / "source/.ci"
        own.mkdir()
        self.stage_script("test", 'echo own >> "${EVENTS}"\n', own)
        self.runner("run", "test")
        self.assertEqual(self.events.read_text().split(), ["shared"], "an untracked .ci/test.sh is not used")
        subprocess.run(["git", "-C", str(self.tmp / "source"), "add", "--chmod=+x", ".ci/test.sh"], check=True)
        self.events.unlink()
        self.runner("run", "test")
        self.assertEqual(self.events.read_text().split(), ["own"])

    def test_options_reach_the_stage_and_no_release_credential_does(self):
        self.stage_script("build", 'echo "${CI_PRODUCT_TARGET}|${CI_OUT##*/}" >> "${EVENTS}"\n')
        self.runner("run", "build", CI_PRODUCT_TARGET="web")
        self.assertEqual(self.events.read_text().strip(), "web|ci-out")
        self.assertEqual(self.result(), "result=passed")

    def test_unknown_stage_or_kind_is_refused(self):
        self.assertEqual(self.runner("run", "quality").returncode, 2)
        env = dict(os.environ, KIND="cobol", RUNNER_TEMP=str(self.tmp / "tmp"), GITHUB_OUTPUT=str(self.output))
        self.assertEqual(subprocess.run(["bash", str(ROOT / "scripts/ci/ci_pipeline_stage.sh"), "run", "build"], env=env, capture_output=True).returncode, 2)


def env_without_job_options() -> dict:
    """This process's environment without the CI_* variables of the job that runs the suite: they steer the stage scripts."""
    return {name: value for name, value in os.environ.items() if not name.startswith("CI_")}


class FakeTools(unittest.TestCase):
    """A project directory and fake npm, node and python3 that record what they are asked to do."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project = self.tmp / "project"
        self.project.mkdir()
        git(self.project, "init", "-q")
        self.calls = self.tmp / "calls"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.env = dict(env_without_job_options(), PATH=f"{self.bin}:{os.environ['PATH']}", CALLS=str(self.calls), TMPDIR=str(self.tmp))

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)

    def run_script(self, kind: str, stage: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(ROOT / f"scripts/ci/{kind}/{stage}.sh")], cwd=self.project, env=self.env, capture_output=True, text=True)

    def start_script(self, kind: str, stage: str) -> subprocess.Popen:
        return subprocess.Popen(["bash", str(ROOT / f"scripts/ci/{kind}/{stage}.sh")], cwd=self.project, env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def recorded(self) -> list:
        return self.calls.read_text().splitlines() if self.calls.exists() else []


CI = "npm ci --no-audit --no-fund"


class NodeSharesTheInstall(FakeTools):
    def setUp(self):
        super().setUp()
        (self.project / "package.json").write_text('{"name":"x"}')
        (self.project / "package-lock.json").write_text("{}")
        self.tool("node", 'echo v22.1.0\n')
        self.tool("npm", 'echo "npm $*" >> "${CALLS}"; if test "$1" = ci; then sleep 0.5; rm -rf node_modules; mkdir node_modules; fi\n')

    def test_build_then_test_install_once(self):
        self.assertEqual(self.run_script("node", "build").returncode, 0)
        self.assertEqual(self.run_script("node", "test").returncode, 0)
        self.assertEqual(self.recorded(), [CI, "npm run build", "npm test"])

    def test_each_script_installs_when_run_alone(self):
        for stage, last in (("test", "npm test"), ("build", "npm run build"), ("lint", "npm run lint")):
            shutil.rmtree(self.project / "node_modules", ignore_errors=True)
            self.calls.write_text("")
            self.assertEqual(self.run_script("node", stage).returncode, 0, stage)
            self.assertEqual(self.recorded(), [CI, last])

    def test_a_changed_lockfile_or_node_version_or_a_foreign_node_modules_installs_again(self):
        self.run_script("node", "build")
        (self.project / "package-lock.json").write_text('{"changed":1}')
        self.run_script("node", "test")
        self.assertEqual(self.recorded().count(CI), 2)
        self.tool("node", 'echo v24.0.0\n')
        self.run_script("node", "test")
        self.assertEqual(self.recorded().count(CI), 3)
        (self.project / "node_modules/.ci-install-stamp").unlink()  # installed by a person, no stamp
        self.run_script("node", "test")
        self.assertEqual(self.recorded().count(CI), 4)

    def test_a_failed_install_leaves_no_stamp_and_the_next_stage_installs(self):
        self.tool("npm", 'echo "npm $*" >> "${CALLS}"; if test "$1" = ci; then mkdir -p node_modules; exit 1; fi\n')
        self.assertNotEqual(self.run_script("node", "build").returncode, 0)
        self.assertFalse((self.project / "node_modules/.ci-install-stamp").exists())
        self.assertNotEqual(self.run_script("node", "test").returncode, 0)
        self.assertEqual(self.recorded().count(CI), 2)

    def test_the_lock_of_a_dead_process_is_taken_over(self):
        lock = self.project / ".git/ci-npm.lock"
        lock.mkdir()
        (lock / "pid").write_text("999999")
        self.assertEqual(self.run_script("node", "test").returncode, 0)
        self.assertFalse(lock.exists())

    def test_no_package_json_is_skipped(self):
        (self.project / "package.json").unlink()
        self.assertEqual(self.run_script("node", "test").returncode, 78)


class EveryScriptRunsWithoutTheStepsBeforeIt(FakeTools):
    """A step left out (NS-51.9): each stage script of each kind runs on a fresh checkout, with no earlier stage."""

    def test_each_stage_of_each_kind_alone(self):
        # SwiftLint is never taken from PATH (scripts/ci/swift-lint.sh): the installed pinned one and its toolchain are stubbed.
        installed = self.tmp / "tools/swiftlint-0.65.1"
        (installed / "bin").mkdir(parents=True)
        (installed / ".ok").touch()
        stub = installed / "bin/swiftlint"
        stub.write_text('#!/usr/bin/env bash\necho "swiftlint $*" >> "${CALLS}"\n')
        stub.chmod(0o755)
        self.env["CI_QUALITY_TOOLS_DIR"] = str(self.tmp / "tools")
        (self.tmp / "usr/lib/swift").mkdir(parents=True)
        (self.tmp / "usr/lib/libsourcekitdInProc.so").touch()
        self.tool("swiftc", f'''echo '{{"paths": {{"runtimeResourcePath": "{self.tmp}/usr/lib/swift"}}}}'\n''')
        for tool in ("flutter", "dart", "swift", "xcodebuild", "dotnet", "npx"):
            self.tool(tool, f'echo "{tool} $*" >> "${{CALLS}}"\n')
        self.tool("npm", 'echo "npm $*" >> "${CALLS}"; test "$1" != ci || mkdir -p node_modules\n')
        self.tool("node", 'echo v22.1.0\n')
        self.tool("python3", 'echo "python3 $*" >> "${CALLS}"; test "$2" != venv || { mkdir -p "$3/bin"; : > "$3/bin/activate"; }\n')
        for tool in ("pip", "python", "ruff"):
            self.tool(tool, f'echo "{tool} $*" >> "${{CALLS}}"\n')
        (self.project / "package.json").write_text('{"name":"x"}')
        (self.project / "package-lock.json").write_text("{}")
        (self.project / "pyproject.toml").write_text("[tool.ruff]\n")
        (self.project / "test_a.py").write_text("def test_a(): pass\n")
        gradlew = self.project / "gradlew"
        gradlew.write_text('#!/usr/bin/env bash\necho "gradlew $*" >> "${CALLS}"\n')
        gradlew.chmod(0o755)
        git(self.project, "add", ".")
        self.env.update(CI_SCHEME="App", CI_DESTINATION="platform=macOS", CI_OUT=str(self.tmp / "out"))
        for kind in ci_pipeline_plan.STAGES_OF_KIND:
            for stage in ("lint", "build", "test"):
                with self.subTest(kind=kind, stage=stage):
                    shutil.rmtree(self.project / "node_modules", ignore_errors=True)
                    shutil.rmtree(self.project / ".venv", ignore_errors=True)
                    self.calls.write_text("")
                    done = self.run_script(kind, stage)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertTrue(self.recorded())


class PythonSharesTheVenv(FakeTools):
    def setUp(self):
        super().setUp()
        (self.project / "pyproject.toml").write_text("[tool.ruff]\n")
        (self.project / "test_a.py").write_text("def test_a(): pass\n")
        (self.project / "requirements-test.txt").write_text("requests\n")
        git(self.project, "add", ".")
        # python3 -m venv DIR makes DIR with an activate script and its own pip, python and ruff; every call is recorded.
        self.tool("python3", '''test "$1" = -m && test "$2" = venv || exit 9
echo "python3 -m venv $3" >> "${CALLS}"; sleep 0.3
mkdir -p "$3/bin"
printf 'export PATH="%s:$PATH"\\n' "$(cd "$3/bin" && pwd)" > "$3/bin/activate"
for tool in pip python ruff; do printf '#!/usr/bin/env bash\\necho "%s $*" >> "${CALLS}"\\n' "${tool}" > "$3/bin/${tool}"; chmod +x "$3/bin/${tool}"; done
''')

    def test_the_test_reuses_the_venv_of_the_build(self):
        self.assertEqual(self.run_script("python", "build").returncode, 0)
        self.assertEqual(self.run_script("python", "test").returncode, 0)
        recorded = [re.sub(r" -o junit_family=xunit1 --junitxml=\S+", "", line) for line in self.recorded()]  # the report
        self.assertEqual(recorded, ["python3 -m venv .venv", "pip install --quiet build", "python -m build", "pip install --quiet pytest",
                                           "pip install --quiet -r requirements-test.txt", "python -m pytest -q"])

    def test_the_test_creates_the_venv_when_it_runs_alone(self):
        self.assertEqual(self.run_script("python", "test").returncode, 0)
        self.assertEqual(self.recorded()[:2], ["python3 -m venv .venv", "pip install --quiet pytest"])

    def test_lint_beside_the_build_creates_one_venv(self):
        lint, build = self.start_script("python", "lint"), self.start_script("python", "build")
        self.assertEqual((lint.wait(timeout=60), build.wait(timeout=60)), (0, 0))
        recorded = self.recorded()
        self.assertEqual(recorded.count("python3 -m venv .venv"), 1)
        self.assertEqual({"pip install --quiet ruff", "pip install --quiet build"} - set(recorded), set())

    def test_no_tracked_tests_is_skipped(self):
        git(self.project, "rm", "-q", "--cached", "test_a.py")
        self.assertEqual(self.run_script("python", "test").returncode, 78)
        self.assertEqual(self.recorded(), [])


if __name__ == "__main__":
    unittest.main()
