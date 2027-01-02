"""Which Java a stage gives Gradle on a machine of its own (scripts/ci/java.sh, CW#1359)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class JavaTests(unittest.TestCase):
    def chosen(self, options: str) -> str:
        with tempfile.TemporaryDirectory() as folder:
            for version in ("1.8.0_4", "17.0.19", "21.0.13", "24-jre", "25.0.5"):
                home = Path(folder, version)
                (home / "bin").mkdir(parents=True)
                if not version.endswith("-jre"):
                    (home / "bin/javac").touch(0o755)
                (home / "release").write_text(f'IMPLEMENTOR="x"\nJAVA_VERSION="{version.removesuffix("-jre")}"\n')
            done = subprocess.run(
                ["bash", "-euc", '. "$1"; echo "${JAVA_HOME:-}|${GRADLE_OPTS}"', "-", str(ROOT / "scripts/ci/java.sh")],
                env={"PATH": os.environ["PATH"], "HOME": folder, "JAVA_HOME": f"{folder}/17.0.19",
                     "JAVA_FOLDERS": f"{folder}/*", "GRADLE_OPTS": "-Da=b", "CI_OPTIONS_JSON": options},
                capture_output=True, text=True, check=True)
            return done.stdout.replace(f"{folder}/", "")

    def test_gradle_gets_the_projects_java_else_25_and_keeps_its_other_options(self) -> None:
        self.assertEqual(self.chosen("{}"), "25.0.5|-Da=b -Dorg.gradle.java.home=25.0.5\n")
        self.assertEqual(self.chosen('{"java_version": "21"}'), "21.0.13|-Da=b -Dorg.gradle.java.home=21.0.13\n")
        self.assertEqual(self.chosen('{"java_version": "8"}'), "1.8.0_4|-Da=b -Dorg.gradle.java.home=1.8.0_4\n")

    def test_a_java_the_machine_lacks_or_cannot_compile_with_is_said_and_its_own_stays(self) -> None:
        for version in ("2", "24"):
            self.assertEqual(self.chosen(f'{{"java_version": "{version}"}}'),
                             f"Java {version} is not on this machine: Gradle runs on the machine's own Java\n17.0.19|-Da=b\n")

    def test_without_a_jobs_options_the_machines_java_stays(self) -> None:
        self.assertEqual(self.chosen(""), "17.0.19|-Da=b\n")


if __name__ == "__main__":
    unittest.main()
