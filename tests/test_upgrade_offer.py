from pathlib import Path
import os
import subprocess
import tempfile
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
OFFER_SCRIPT = REPO_ROOT / "packages/update-aura/aurora-upgrade-offer.sh"


class UpgradeOfferTests(unittest.TestCase):
    def _run(self, dt_files, *, forced=False, shell="sh", user_defer=None, sys_defer=None, check_no_leak=False):
        with tempfile.TemporaryDirectory() as td:
            chosen = Path(td) / "chosen"
            chosen.mkdir()
            for key, value in dt_files.items():
                (chosen / key).write_bytes(value.encode() + b"\0")
            state = Path(td) / "state"
            state.mkdir()
            u_defer = Path(td) / "user-defer"
            if user_defer is not None:
                u_defer.write_text(user_defer)
            if sys_defer is not None:
                (state / "offer-deferred").write_text(sys_defer)
            env = os.environ.copy()
            env["AURORA_OFFER_CHOSEN_DIR"] = str(chosen)
            env["AURORA_OFFER_STATE_DIR"] = str(state)
            env["AURORA_OFFER_USER_DEFER"] = str(u_defer)
            if forced:
                cmd = f'(AURORA_OFFER_FORCE=1 . "{OFFER_SCRIPT}")'
                args = [shell, "-c", cmd]
            else:
                cmd = f'. "{OFFER_SCRIPT}"'
                if check_no_leak:
                    cmd += '; type aura_ge_b23 >/dev/null 2>&1 && echo LEAK_FN; [ -n "${os_fw:-}" ] && echo LEAK_VAR; true'
                args = [shell, "-i", "-c", cmd]
            res = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("convert", res.stdout.lower())
            self.assertNotIn("LEAK_", res.stdout)
            return res.stdout

    def test_non_apple_silent_and_no_shell_leak(self):
        for forced in (False, True):
            out = self._run({}, forced=forced, check_no_leak=not forced)
            self.assertEqual(out, "")

    def test_missing_stage2_tag_both_paths_no_update_or_reboot(self):
        dt = {
            "aurora,os-fw-version": "27.2",
            "aurora,system-fw-version": "27.2",
            "aurora,aura-stage1-version": "1.0.0b23",
        }
        for forced in (False, True):
            out = self._run(dt, forced=forced)
            low = out.lower()
            self.assertIn("unavailable", low)
            self.assertIn("cannot be determined", low)
            self.assertIn("boot configuration", low)
            for forbidden in ("sudo", "update-aura", "upgrade-aura", "reboot", "restart"):
                self.assertNotIn(forbidden, low, f"forced={forced}: unexpected {forbidden!r} in {out!r}")

    def test_known_stale_stage2_tag_both_paths(self):
        dt = {
            "aurora,os-fw-version": "27.2",
            "aurora,system-fw-version": "27.2",
            "aurora,aura-stage1-version": "1.0.0b23",
            "aurora,aura-stage2-version": "1.0.0b22.1",
        }
        for forced in (False, True):
            out = self._run(dt, forced=forced)
            self.assertIn("Stage 2 update needed", out)
            self.assertIn("1.0.0b22.1", out)
            self.assertIn("update-aura refreshes Stage 2 from installed packages", out)
            self.assertIn("next-boot trial", out)
            self.assertIn("aurora-stage2-commit.service", out)
            self.assertNotIn("upgrade-aura", out)
            self.assertNotIn("reboot", out.lower())

    def test_matched_b23_pair_silent_both_paths(self):
        dt = {
            "aurora,os-fw-version": "27.2",
            "aurora,system-fw-version": "27.2",
            "aurora,aura-stage1-version": "1.0.0b23",
            "aurora,aura-stage2-version": "1.0.0b23",
        }
        for forced in (False, True):
            self.assertEqual(self._run(dt, forced=forced), "")

    def test_b21_point_release_and_asahi_legacy_offer_upgrade(self):
        for dt, expect_ver in [
            ({"aurora,os-fw-version": "27.10", "aurora,aura-stage1-version": "1.0.0b21.2"}, "1.0.0b21.2"),
            ({"asahi,os-fw-version": "27.2", "asahi,m1n1-stage1-version": "v1.4.14"}, "v1.4.14"),
        ]:
            for forced in (False, True):
                out = self._run(dt, forced=forced)
                self.assertIn("sudo aurora-stub upgrade-aura --version beta", out)
                self.assertIn("keeps your configured channel unchanged", out)
                self.assertIn("Stage 2 may arm independently", out)
                self.assertIn(expect_ver, out)
                self.assertNotIn("unknown", out)

    def test_stub_upgrade_offer_prints_version_beta_both_paths(self):
        dt = {"aurora,os-fw-version": "26.6.2", "aurora,system-fw-version": "27.2"}
        for forced in (False, True):
            out = self._run(dt, forced=forced)
            self.assertIn("sudo aurora-stub upgrade-stub --version beta", out)
            self.assertIn("keeps your configured channel unchanged", out)
            self.assertIn("Stage 2 may arm independently", out)

    def test_sysfw_floor_and_timed_deferral(self):
        now = int(time.time())
        dt = {"aurora,os-fw-version": "26.6.2", "aurora,system-fw-version": "26.6.2"}
        for forced in (False, True):
            out = self._run(dt, forced=forced)
            self.assertIn("Update macOS first", out)
            self.assertIn("sudo aurora-stub upgrade-stub --version beta", out)
            self.assertIn("keeps your configured channel unchanged", out)
            self.assertIn("Stage 2 may arm independently", out)
            self.assertEqual(self._run(dt, forced=forced, sys_defer=str(now + 3600)), "")
            self.assertIn("Update macOS first", self._run(dt, forced=forced, sys_defer=str(now - 60)))


if __name__ == "__main__":
    unittest.main()
