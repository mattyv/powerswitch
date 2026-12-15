import importlib.util
from importlib.machinery import SourceFileLoader
import json
import pathlib
import sys
import tempfile
import unittest


SPEC = importlib.util.spec_from_loader(
    "powerswitch", SourceFileLoader("powerswitch", "powerswitch")
)
mod = importlib.util.module_from_spec(SPEC)
sys.modules["powerswitch"] = mod
SPEC.loader.exec_module(mod)
class CpuUtilizationTests(unittest.TestCase):
    """Intent: derive normalized CPU capacity use from controlled procfs snapshots."""

    def test_parses_aggregate_cpu_and_counts_iowait_as_idle(self):
        snapshot = "cpu  100 10 30 400 20 5 5 0 0 0\ncpu0 1 2 3 4 5 6 7 8\n"

        self.assertEqual(mod.parse_cpu_times(snapshot), (570, 420))

    def test_computes_busy_fraction_between_two_snapshots(self):
        previous = (1000, 600)
        current = (1100, 620)

        self.assertAlmostEqual(mod.cpu_utilization(previous, current), 0.8)

    def test_rejects_snapshot_without_elapsed_cpu_time(self):
        self.assertIsNone(mod.cpu_utilization((1000, 600), (1000, 600)))

    def test_rejects_empty_proc_stat(self):
        with self.assertRaises(ValueError):
            mod.parse_cpu_times("")


class TrayIconTests(unittest.TestCase):
    def test_uses_gnome_icon_for_each_power_profile(self):
        self.assertEqual(mod.profile_icon("performance"), "power-profile-performance-symbolic")
        self.assertEqual(mod.profile_icon("balanced"), "power-profile-balanced-symbolic")
        self.assertEqual(mod.profile_icon("power-saver"), "power-profile-power-saver-symbolic")


class AutoPerformancePolicyTests(unittest.TestCase):
    """Intent: switch only after sustained load and keep time as an explicit input."""

    def test_enters_performance_after_five_consecutive_hot_samples(self):
        policy = mod.AutoPerformancePolicy()

        for sample_number in range(4):
            self.assertEqual(policy.observe(0.5, sample_number * 2), "balanced")
        self.assertEqual(policy.observe(0.5, 8), "performance")
        self.assertEqual(vars(policy), {
            "profile": "performance",
            "hot_samples": 0,
            "cool_samples": 0,
            "last_switch_at": 8,
        })

    def test_a_cool_sample_breaks_the_hot_streak(self):
        policy = mod.AutoPerformancePolicy()

        for now, utilization in enumerate((0.8, 0.8, 0.49, 0.8, 0.8, 0.8, 0.8)):
            self.assertEqual(policy.observe(utilization, now * 2), "balanced")
        self.assertEqual(policy.observe(0.8, 14), "performance")

    def test_returns_to_balanced_after_thirty_consecutive_cool_samples(self):
        policy = mod.AutoPerformancePolicy()
        for sample_number in range(5):
            policy.observe(0.8, sample_number * 2)

        for sample_number in range(29):
            self.assertEqual(policy.observe(0.35, 10 + sample_number * 2), "performance")
        self.assertEqual(policy.observe(0.35, 68), "balanced")

    def test_minimum_dwell_blocks_an_immediate_second_switch(self):
        policy = mod.AutoPerformancePolicy()
        for sample_number in range(5):
            policy.observe(0.8, sample_number * 2)
        for sample_number in range(30):
            policy.observe(0.35, 10 + sample_number * 2)

        for now in (70, 72, 74, 76, 78):
            self.assertEqual(policy.observe(0.9, now), "balanced")
        self.assertEqual(policy.observe(0.9, 128), "performance")

    def test_reset_samples_preserves_the_selected_profile(self):
        policy = mod.AutoPerformancePolicy()
        for sample_number in range(5):
            policy.observe(0.8, sample_number * 2)
        policy.observe(0.1, 10)

        policy.reset_samples()

        self.assertEqual(policy.profile, "performance")
        for sample_number in range(29):
            self.assertEqual(policy.observe(0.1, 12 + sample_number * 2), "performance")


class ManualOverrideTests(unittest.TestCase):
    """Intent: an unheld external profile change pauses AC automation for the session."""

    def test_unheld_external_change_pauses_auto_mode(self):
        self.assertTrue(mod.should_pause_auto(
            auto_enabled=True,
            on_battery=False,
            was_held=False,
            held=False,
            active="performance",
            requested="balanced",
        ))

    def test_own_write_and_hold_release_do_not_pause_auto_mode(self):
        common = {"auto_enabled": True, "on_battery": False, "held": False}
        self.assertFalse(mod.should_pause_auto(
            **common, was_held=False, active="performance", requested="performance"
        ))
        self.assertFalse(mod.should_pause_auto(
            **common, was_held=True, active="performance", requested="balanced"
        ))


class ConfigTests(unittest.TestCase):
    """Intent: accept the new boolean without breaking existing profile-only configs."""

    def setUp(self):
        self.original_config = mod.CONFIG
        self.temp_dir = tempfile.TemporaryDirectory()
        mod.CONFIG = pathlib.Path(self.temp_dir.name) / "powerswitch.json"

    def tearDown(self):
        mod.CONFIG = self.original_config
        self.temp_dir.cleanup()

    def write(self, value):
        mod.CONFIG.write_text(json.dumps(value))

    def test_existing_config_defaults_auto_mode_off(self):
        self.write({"ac": "performance", "battery": "balanced"})

        self.assertEqual(mod.load(), {
            "ac": "performance",
            "battery": "balanced",
            "auto_performance_ac": False,
        })

    def test_loads_boolean_auto_mode(self):
        self.write({"auto_performance_ac": True})

        self.assertEqual(mod.load(), {
            "ac": "balanced",
            "battery": "power-saver",
            "auto_performance_ac": True,
        })

    def test_rejects_string_auto_mode(self):
        self.write({"auto_performance_ac": "yes"})

        self.assertEqual(mod.load(), mod.DEFAULTS)


class CliTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock, patch
        self.patchers = [patch.object(mod, 'proxy'), patch.object(mod, 'load'),
                         patch.object(mod, 'save')]
        self.proxy, self.load, self.save = [p.start() for p in self.patchers]
        self.addCleanup(lambda: [p.stop() for p in self.patchers])
        self.upower, self.ppd = Mock(), Mock()
        self.proxy.side_effect = [self.upower, self.ppd]
        self.load.return_value = dict(mod.DEFAULTS)
        values = {'OnBattery': False, 'ActiveProfile': 'balanced', 'ActiveProfileHolds': []}
        def get(name):
            value = Mock()
            value.unpack.return_value = values[name]
            return value
        self.upower.get_cached_property.side_effect = get
        self.ppd.get_cached_property.side_effect = get
        self.values = values
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('performance',)

    def test_status_reads_live_state_without_writing(self):
        state = mod.cli_command('status')
        self.assertEqual(state['active_profile'], 'balanced')
        self.save.assert_not_called()
        self.ppd.get_connection.assert_not_called()

    def test_on_persists_and_disables_ac_auto(self):
        self.load.return_value['auto_performance_ac'] = True
        state = mod.cli_command('on')
        self.assertEqual(state['active_profile'], 'performance')
        self.assertEqual(self.save.call_args.args[0]['ac'], 'performance')
        self.assertFalse(self.save.call_args.args[0]['auto_performance_ac'])

    def test_hold_blocks_configuration_and_write(self):
        self.values['ActiveProfileHolds'] = [{'ApplicationId': 'test'}]
        with self.assertRaises(mod.CliError) as caught:
            mod.cli_command('on')
        self.assertEqual(caught.exception.code, 'held')
        self.save.assert_not_called()
        self.ppd.get_connection.assert_not_called()

    def test_apply_failure_reports_saved_configuration(self):
        self.ppd.get_connection.return_value.call_sync.side_effect = RuntimeError('denied')
        with self.assertRaises(mod.CliError) as caught:
            mod.cli_command('on')
        self.assertTrue(caught.exception.details['config_saved'])
        self.save.assert_called_once()

    def test_toggle_on_battery_preserves_ac_auto(self):
        self.values['OnBattery'] = True
        self.values['ActiveProfile'] = 'performance'
        self.load.return_value['auto_performance_ac'] = True
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        state = mod.cli_command('toggle')
        self.assertEqual(state['config']['battery'], 'balanced')
        self.assertTrue(state['config']['auto_performance_ac'])

    def test_off_restores_remembered_auto_and_restarts_daemon(self):
        from unittest.mock import patch, Mock
        self.values['ActiveProfile'] = 'performance'
        self.load.return_value[mod.RESTORE_AUTO_AC] = True
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        snapshots = []
        self.save.side_effect = lambda cfg: snapshots.append(dict(cfg))
        with patch.object(mod, 'systemctl', return_value=Mock(returncode=0)) as systemctl:
            state = mod.cli_command('off')
        self.assertFalse(snapshots[0][mod.AUTO_PERFORMANCE_AC])
        self.assertTrue(snapshots[1][mod.AUTO_PERFORMANCE_AC])
        self.assertNotIn(mod.RESTORE_AUTO_AC, state['config'])
        systemctl.assert_called_once_with('try-restart', mod.SERVICE)

    def test_repeated_on_keeps_restoration_marker(self):
        self.load.return_value[mod.RESTORE_AUTO_AC] = True
        state = mod.cli_command('on')
        self.assertTrue(state['config'][mod.RESTORE_AUTO_AC])

    def test_restore_failure_reports_partial_state_and_retains_marker(self):
        from unittest.mock import patch, Mock
        self.values['ActiveProfile'] = 'performance'
        self.load.return_value[mod.RESTORE_AUTO_AC] = True
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        with patch.object(mod, 'systemctl', return_value=Mock(returncode=1, stderr='failed')):
            with self.assertRaises(mod.CliError) as caught:
                mod.cli_command('off')
        self.assertEqual(caught.exception.code, 'restore_failed')
        self.assertTrue(self.save.call_args.args[0][mod.RESTORE_AUTO_AC])

    def test_explicit_restore_on_ac_and_reject_on_battery(self):
        from unittest.mock import patch, Mock
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        with patch.object(mod, 'systemctl', return_value=Mock(returncode=0)):
            self.assertTrue(mod.cli_command('off', True)['config'][mod.AUTO_PERFORMANCE_AC])
        self.proxy.side_effect = [self.upower, self.ppd]
        self.values['OnBattery'] = True
        with self.assertRaises(mod.CliError):
            mod.cli_command('off', True)

    def test_repeated_off_preserves_enabled_auto(self):
        from unittest.mock import patch, Mock
        self.values['ActiveProfile'] = 'performance'
        self.load.return_value[mod.RESTORE_AUTO_AC] = True
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        with patch.object(mod, 'systemctl', return_value=Mock(returncode=0)):
            first = mod.cli_command('off')
            self.assertTrue(first['config'][mod.AUTO_PERFORMANCE_AC])
            self.values['ActiveProfile'] = 'balanced'
            self.proxy.side_effect = [self.upower, self.ppd]
            second = mod.cli_command('off')
        self.assertTrue(second['config'][mod.AUTO_PERFORMANCE_AC])

    def test_manual_off_stays_manual(self):
        from unittest.mock import patch
        self.ppd.get_connection.return_value.call_sync.return_value.unpack.return_value = ('balanced',)
        with patch.object(mod, 'systemctl') as systemctl:
            state = mod.cli_command('off')
        self.assertFalse(state['config'][mod.AUTO_PERFORMANCE_AC])
        systemctl.assert_not_called()


class SaveAndInstallTests(unittest.TestCase):
    def test_save_creates_directory_and_leaves_no_temporary_file(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            config = pathlib.Path(directory) / "nested" / "powerswitch.json"
            with patch.object(mod, "CONFIG", config):
                mod.save(dict(mod.DEFAULTS))
            self.assertEqual(json.loads(config.read_text()), mod.DEFAULTS)
            self.assertEqual(list(config.parent.iterdir()), [config])

    def test_save_cleans_up_if_replace_fails(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            config = pathlib.Path(directory) / "powerswitch.json"
            with patch.object(mod, "CONFIG", config), patch.object(
                    pathlib.Path, "replace", side_effect=OSError("failure")):
                with self.assertRaises(OSError):
                    mod.save(dict(mod.DEFAULTS))
            self.assertEqual(list(pathlib.Path(directory).iterdir()), [])

    def test_install_respects_codex_home(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            home = pathlib.Path(directory) / "home"
            codex = pathlib.Path(directory) / "custom-codex"
            with patch.dict(mod.os.environ, {"CODEX_HOME": str(codex)}), patch.object(
                    pathlib.Path, "home", return_value=home):
                mod.install_skill()
            self.assertTrue((codex / "skills/powerswitch/SKILL.md").is_file())
            self.assertTrue((home / ".claude/skills/powerswitch/SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
