"""Pictures of store information (Agent State NS-56.6): written below store/ once, never replaced; against the stand-in of
the bucket."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_screenshots import SECRET, StandInTest  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"
KEY = "store/example/app_store/icon/icon.png"


class StoreFilesTests(StandInTest):
    def item(self, ident: int, name: str, content: bytes) -> dict:
        path = self.work / name
        path.write_bytes(content)
        return {"id": ident, "path": str(path), "sha256": hashlib.sha256(content).hexdigest()}

    def send(self, files: list, **facts) -> tuple[list, subprocess.CompletedProcess]:
        listed = json.dumps({"project": "example", "store": "app_store", "field": "icon", "files": files, **facts})
        done = subprocess.run([sys.executable, str(ROOT / "scripts/ci/store_files.py"), "-"], input=listed,
                              env={**self.env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)
        self.assertNotIn(SECRET, done.stdout + done.stderr)
        return json.loads(done.stdout.splitlines()[-1])["results"] if done.returncode == 0 else [], done

    def test_a_picture_is_written_once_and_never_replaced(self):
        first = self.item(0, "icon.png", PNG + b"one")
        self.assertEqual(self.send([first])[0], [{"id": 0, "ok": True}])
        self.assertEqual(self.server.fake.objects[KEY], PNG + b"one")
        self.assertEqual(self.send([first])[0], [{"id": 0, "ok": True}])
        results, _ = self.send([self.item(1, "icon.png", PNG + b"two"), self.item(2, "b.png", PNG),
                                self.item(3, "c.png", b"no picture")])
        self.assertEqual([r["ok"] for r in results], [False, True, False])
        self.assertIn("another picture", results[0]["why"])
        self.assertEqual(self.server.fake.objects[KEY], PNG + b"one")

    def test_a_folder_that_is_none_writes_nothing(self):
        held = set(self.server.fake.objects)
        results, done = self.send([self.item(0, "icon.png", PNG)], field="..")
        written = [key for key in self.server.fake.objects if key not in held]
        self.assertEqual((results, done.returncode, written), ([], 1, []))


if __name__ == "__main__":
    unittest.main()
