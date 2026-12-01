"""Retirement guards for Android's product-owned generic screenshot route."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class AndroidScreenshotRetirementTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load((ROOT / '.github/workflows/android.yml').read_text())
        self.dispatch = yaml.safe_load((ROOT / '.github/workflows/central-ci-dispatch.yml').read_text())

    def test_legacy_capture_jobs_are_retired(self):
        self.assertEqual(set(self.workflow['jobs']), {'physical_performance', 'resolve_host', 'ci'})
        self.assertNotIn('screenshot-review', str(self.workflow['jobs']))

    def test_retained_device_and_publication_authority(self):
        physical = self.workflow['jobs']['physical_performance']
        self.assertEqual(physical['runs-on'], 'macos-latest-xl')
        self.assertEqual(physical['if'], "${{ inputs.test_profile == 'physical-performance' }}")
        self.assertFalse(physical['concurrency']['cancel-in-progress'])
        self.assertNotIn('strategy', physical)
        self.assertEqual(self.workflow['jobs']['ci']['if'], "${{ inputs.test_profile == 'play' }}")
        self.assertEqual(self.dispatch['jobs']['android_release']['with']['test_profile'], 'play')
