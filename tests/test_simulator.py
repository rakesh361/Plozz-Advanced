"""Exercise missing runner runtime/device recovery without touching local Xcode."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'simulator', ROOT / 'overlay/tools/select-ci-tvos-simulator.py')
simulator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(simulator)
RUNTIME = 'com.apple.CoreSimulator.SimRuntime.tvOS-27-0'
EMPTY = {'devices': {}}
READY = {'devices': {RUNTIME: [
    {'name': 'Apple TV Plozz Advanced CI', 'udid': 'fixture', 'isAvailable': True}]}}
RUNTIMES = {'runtimes': [{'identifier': RUNTIME, 'isAvailable': True}]}
TYPES = {'devicetypes': [{'name': 'Apple TV 4K (at 1080p)', 'identifier': 'tv-type'}]}


class SimulatorTests(unittest.TestCase):
    def test_workflow_prepares_device_after_build_and_passes_it_to_tests(self):
        workflow = (ROOT / '.github/workflows/build.yml').read_text()
        before_tests, step = workflow.split('      - name: Test Advanced features and version display\n')
        self.assertIn('      - name: Build unsigned tvOS IPA\n', before_tests)
        self.assertNotIn('--prepare', before_tests)
        block = step.split('        run: |\n')[1].split('      - name:')[0]
        script = '\n'.join(line[10:] for line in block.splitlines())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            personal = root / 'work/source/tools/personal'
            personal.mkdir(parents=True)
            (personal / 'environment.sh').write_text('test -d tools/personal || return 1\n')
            (personal.parent / 'select-ci-tvos-simulator.py').write_text(
                'import sys\nassert sys.argv[1:] == ["--sdk-version", "27.0", "--prepare"]\nprint("fixture")\n')
            (personal / 'test-tv.sh').write_text('test "$PLOZZ_SIM_ID" = fixture\n')
            (root / 'xcrun').write_text('#!/bin/sh\necho 27.0\n')
            (root / 'xcrun').chmod(0o755)
            result = subprocess.run(['bash', '-c', script], cwd=root, capture_output=True,
                env={**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH']})
            self.assertEqual(result.returncode, 0, result.stderr)

    @patch.object(simulator.subprocess, 'run')
    @patch.object(simulator, 'simctl_list', return_value=READY)
    def test_existing_device_is_boot_checked(self, listing, run):
        self.assertEqual(simulator.prepare_device('27.0')[0], 'fixture')
        run.assert_called_once_with(['xcrun', 'simctl', 'bootstatus', 'fixture', '-b'],
                                    stdout=simulator.sys.stderr, check=True, timeout=300)

    @patch.object(simulator.subprocess, 'check_output', return_value='fresh\n')
    @patch.object(simulator.subprocess, 'run')
    @patch.object(simulator, 'simctl_list', side_effect=[EMPTY, RUNTIMES, TYPES])
    def test_installed_runtime_with_no_device_creates_one(self, listing, run, create):
        self.assertEqual(simulator.prepare_device('27.0')[0], 'fresh')
        self.assertEqual(create.call_args.args[0], [
            'xcrun', 'simctl', 'create', 'Apple TV Plozz Advanced CI', 'tv-type', RUNTIME])
        self.assertEqual(run.call_args.args[0], [
            'xcrun', 'simctl', 'bootstatus', 'fresh', '-b'])

    @patch.object(simulator.subprocess, 'check_output', return_value='fresh\n')
    @patch.object(simulator.subprocess, 'run', side_effect=[subprocess.CalledProcessError(2, 'boot'), None])
    @patch.object(simulator, 'simctl_list', side_effect=[READY, RUNTIMES, TYPES])
    def test_failed_existing_boot_recovers_with_new_device(self, listing, run, create):
        self.assertEqual(simulator.prepare_device('27.0')[0], 'fresh')
        self.assertEqual([call.args[0][3] for call in run.call_args_list], ['fixture', 'fresh'])

    @patch.object(simulator.subprocess, 'check_output', return_value='fresh\n')
    @patch.object(simulator.subprocess, 'run', side_effect=subprocess.CalledProcessError(2, 'boot'))
    @patch.object(simulator, 'simctl_list', side_effect=[READY, RUNTIMES, TYPES])
    def test_failed_fresh_device_boot_stops_setup(self, listing, run, create):
        with self.assertRaises(subprocess.CalledProcessError):
            simulator.prepare_device('27.0')
        self.assertEqual(run.call_count, 2)

    @patch.object(simulator.subprocess, 'check_output', return_value='fresh\n')
    @patch.object(simulator.subprocess, 'run')
    @patch.object(simulator, 'simctl_list', side_effect=[EMPTY, {}, RUNTIMES, TYPES])
    def test_missing_runtime_downloads_exact_sdk_before_creating_device(self, listing, run, create):
        self.assertEqual(simulator.prepare_device('27.0')[0], 'fresh')
        self.assertEqual(run.call_args_list[0].args[0], [
            'xcodebuild', '-downloadPlatform', 'tvOS', '-buildVersion', '27.0'])
        self.assertEqual(run.call_count, 2)

    @patch.object(simulator.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'download'))
    @patch.object(simulator, 'simctl_list', side_effect=[EMPTY, {}])
    def test_failed_download_stops_setup(self, listing, run):
        with self.assertRaises(subprocess.CalledProcessError):
            simulator.prepare_device('27.0')

    @patch.object(simulator.subprocess, 'run')
    @patch.object(simulator, 'simctl_list', side_effect=[EMPTY, {}, {}])
    def test_unavailable_runtime_after_download_stops_setup(self, listing, run):
        with self.assertRaisesRegex(ValueError, 'unavailable after installation'):
            simulator.prepare_device('27.0')
        self.assertEqual(run.call_count, 1)

    def test_other_os_and_unavailable_devices_cannot_satisfy_selection(self):
        for devices in [
            {'devices': {RUNTIME.replace('27-0', '27-2'): READY['devices'][RUNTIME]}},
            {'devices': {RUNTIME: [dict(READY['devices'][RUNTIME][0], isAvailable=False)]}},
        ]:
            with self.assertRaises(ValueError):
                simulator.select_device(devices, '27.0')
