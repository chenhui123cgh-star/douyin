"""浏览器内核选择、UA 派生与每账号环境目录的单元测试（不需要真实启动浏览器）。"""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops import fingerprint
from dyops.browser import EdgeBrowserService
from dyops.config import (
    AppConfig,
    browser_kind,
    find_bundled_chromium,
    find_packaged_chromium,
)
from dyops.profile_manager import (
    ProfileManager,
    executable_version,
    ua_version,
    user_agent_for,
)


class BundledChromiumTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        patcher = mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)

    def _make(self, name: str, subdir: str) -> Path:
        executable = self.root / name / subdir / "chrome.exe"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b"MZ")
        return executable

    def test_picks_highest_revision(self) -> None:
        self._make("chromium-1140", "chrome-win")
        newest = self._make("chromium-1200", "chrome-win64")
        self.assertEqual(find_bundled_chromium(), newest)

    def test_ignores_headless_shell(self) -> None:
        bundled = self._make("chromium-1200", "chrome-win64")
        self._make("chromium_headless_shell-1200", "chrome-win")
        self.assertEqual(find_bundled_chromium(), bundled)

    def test_returns_none_without_playwright_browsers(self) -> None:
        self.assertIsNone(find_bundled_chromium())

    def test_config_prefers_explicit_executable(self) -> None:
        explicit = self.root / "chrome.exe"
        explicit.write_bytes(b"MZ")
        cfg = AppConfig(browser_executable=explicit)
        self.assertEqual(cfg.resolved_browser_executable(), explicit)
        self.assertEqual(cfg.resolved_browser_kind(), "chrome")

    def test_config_falls_back_to_bundled_chromium(self) -> None:
        bundled = self._make("chromium-1200", "chrome-win64")
        # 本机可能真的存在 runtime/browser（构建后），这里强制它不存在才能测到回退链路
        with mock.patch("dyops.config.find_packaged_chromium", return_value=None):
            self.assertEqual(AppConfig().resolved_browser_executable(), bundled)


class PackagedChromiumTests(unittest.TestCase):
    """随包内核：程序目录/runtime/browser，优先于本机 Playwright 缓存。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = mock.patch("dyops.config.bundle_browser_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _make(self, subdir: str) -> Path:
        executable = self.root / subdir / "chrome.exe"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b"MZ")
        return executable

    def test_finds_chrome_win64_layout(self) -> None:
        expected = self._make("chrome-win64")
        self.assertEqual(find_packaged_chromium(), expected)

    def test_finds_revision_layout(self) -> None:
        self._make("chromium-1140/chrome-win64")
        newest = self._make("chromium-1200/chrome-win64")
        self.assertEqual(find_packaged_chromium(), newest)

    def test_ignores_headless_shell_beside_it(self) -> None:
        expected = self._make("chrome-win64")
        shell = self.root / "chromium_headless_shell-1200" / "chrome-win64"
        shell.mkdir(parents=True)
        (shell / "chrome.exe").write_bytes(b"MZ")
        self.assertEqual(find_packaged_chromium(), expected)

    def test_returns_none_when_bundle_missing(self) -> None:
        self.assertIsNone(find_packaged_chromium())

    def test_packaged_wins_over_playwright_cache(self) -> None:
        packaged = self._make("chrome-win64")
        with tempfile.TemporaryDirectory() as cache_dir:
            cache = Path(cache_dir) / "chromium-1200" / "chrome-win64"
            cache.mkdir(parents=True)
            (cache / "chrome.exe").write_bytes(b"MZ")
            with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": cache_dir}):
                self.assertEqual(AppConfig().resolved_browser_executable(), packaged)
                self.assertEqual(AppConfig().browser_source(), "随包内核")


class UserAgentTests(unittest.TestCase):
    def test_ua_version_uses_major_only(self) -> None:
        self.assertEqual(ua_version("143.0.7499.4"), "143.0.0.0")
        self.assertEqual(ua_version("156.0.4314.42"), "156.0.0.0")
        self.assertEqual(ua_version(""), "")

    def test_user_agent_has_no_headless_marker(self) -> None:
        fake = Path(r"C:\fake\chrome.exe")
        with mock.patch("dyops.profile_manager.executable_version", return_value="143.0.7499.4"):
            agent = user_agent_for(fake, "chrome")
        self.assertIn("Chrome/143.0.0.0", agent)
        self.assertNotIn("Headless", agent)
        self.assertNotIn("Edg/", agent)

    def test_edge_kernel_keeps_edg_suffix(self) -> None:
        fake = Path(r"C:\fake\msedge.exe")
        with mock.patch("dyops.profile_manager.executable_version", return_value="156.0.4314.42"):
            agent = user_agent_for(fake, "edge")
        self.assertIn("Chrome/156.0.0.0", agent)
        self.assertIn("Edg/156.0.0.0", agent)

    def test_browser_kind(self) -> None:
        self.assertEqual(browser_kind(Path(r"C:\x\msedge.exe")), "edge")
        self.assertEqual(browser_kind(Path(r"C:\x\chrome.exe")), "chrome")
        self.assertEqual(browser_kind(None), "chrome")

    def test_missing_executable_has_no_version(self) -> None:
        self.assertEqual(executable_version(Path(r"C:\definitely\missing.exe")), "")


class LaunchOptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = EdgeBrowserService(AppConfig(browser_executable=Path(r"C:\fake\chrome.exe")))

    def test_no_channel_and_new_headless(self) -> None:
        options = self.service.launch_options(Path(r"C:\fake\chrome.exe"), True)
        self.assertNotIn("channel", options)
        self.assertEqual(options["executable_path"], r"C:\fake\chrome.exe")
        # Playwright 1.48 自带 --headless=old，Chrome 143 已删除旧无头
        self.assertFalse(options["headless"])
        self.assertIn("--headless=new", options["args"])

    def test_visible_mode_has_no_headless_flag(self) -> None:
        options = self.service.launch_options(Path(r"C:\fake\chrome.exe"), False)
        self.assertNotIn("--headless=new", options["args"])
        self.assertFalse(options["headless"])

    def test_stealth_script_is_minimal(self) -> None:
        script = EdgeBrowserService.STEALTH_SCRIPT
        self.assertIn("webdriver", script)
        for fake in ("Intel Iris OpenGL Engine", "Chrome PDF Viewer", "plugins"):
            self.assertNotIn(fake, script)


class ProfileManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = ProfileManager(Path(self.temp.name) / "profiles")

    def test_profile_dir_is_per_account(self) -> None:
        first = self.manager.profile_dir("acc-1")
        second = self.manager.profile_dir("acc-2")
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, second.parent)

    def test_fingerprint_is_stable_and_persisted(self) -> None:
        first = self.manager.fingerprint("acc-1")
        second = self.manager.fingerprint("acc-1")
        self.assertEqual(first, second)
        self.assertTrue((self.manager.profile_dir("acc-1") / "fingerprint.json").is_file())
        self.assertNotEqual(first, self.manager.fingerprint("acc-2"))

    def test_reset_removes_directory(self) -> None:
        self.manager.fingerprint("acc-1")
        self.assertTrue(self.manager.reset("acc-1"))
        self.assertFalse(self.manager.profile_dir("acc-1").exists())
        self.assertFalse(self.manager.reset("acc-1"))

    def test_unsafe_account_id_is_sanitised(self) -> None:
        directory = self.manager.profile_dir("../../evil name")
        self.assertEqual(directory.parent, self.manager.root)

    def test_context_options_are_stable_and_isolated(self) -> None:
        first = self.manager.context_options("acc-1")
        self.assertEqual(first, self.manager.context_options("acc-1"))
        self.assertNotEqual(first, self.manager.context_options("acc-2"))

    def test_context_options_keep_viewport_inside_screen(self) -> None:
        for index in range(12):
            options = self.manager.context_options("acc-{}".format(index))
            self.assertLessEqual(options["viewport"]["width"], options["screen"]["width"])
            self.assertLessEqual(options["viewport"]["height"], options["screen"]["height"])
            self.assertGreater(options["device_scale_factor"], 0)

    def test_legacy_fingerprint_file_is_normalised(self) -> None:
        path = self.manager.profile_dir("old") / "fingerprint.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        # 早期版本只写 seed / hardware_concurrency，没有 viewport 与 dpr
        path.write_text('{"seed": 1, "hardware_concurrency": 8, "screen": [1920, 1080]}', encoding="utf-8")
        options = self.manager.context_options("old")
        self.assertEqual(options["screen"], {"width": 1920, "height": 1080})
        self.assertEqual(options["device_scale_factor"], 1)
        self.assertLessEqual(options["viewport"]["width"], 1920)

    def test_legacy_file_backfill_is_deterministic(self) -> None:
        path = self.manager.profile_dir("old2") / "fingerprint.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"seed": 7, "screen": [1920, 1080]}', encoding="utf-8")
        first = self.manager.fingerprint("old2")
        # 补齐后要写回磁盘，且再读一次结果相同（否则等于每次换一台电脑）
        self.assertIn("hardware_concurrency", first)
        self.assertIn("device_memory", first)
        second = self.manager.fingerprint("old2")
        self.assertEqual(first, second)
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["hardware_concurrency"], first["hardware_concurrency"])

    def test_device_profile_carries_kernel_version(self) -> None:
        device = self.manager.device("acc-1", "143.0.7499.4")
        self.assertEqual(device["ua_major"], "143")
        self.assertEqual(device["ua_version"], "143.0.7499.4")
        # 内核版本变了，档案里的屏幕/硬件不能跟着变（跨版本仍然同一台机器）
        plain = self.manager.device("acc-1", "")
        for key in ("screen", "viewport", "device_scale_factor", "hardware_concurrency", "device_memory"):
            self.assertEqual(device[key], plain[key])


class FingerprintScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = {
            "ua_major": "143",
            "ua_version": "143.0.7499.4",
            "hardware_concurrency": 8,
            "device_memory": 16,
            "languages": ["zh-CN", "zh"],
        }

    def test_headers_use_google_chrome_brand(self) -> None:
        headers = fingerprint.extra_headers(self.profile)
        self.assertIn('"Google Chrome";v="143"', headers["Sec-CH-UA"])
        self.assertEqual(headers["Sec-CH-UA-Platform"], '"Windows"')
        self.assertEqual(headers["Sec-CH-UA-Mobile"], "?0")
        self.assertIn("zh-CN", headers["Accept-Language"])

    def test_headers_without_kernel_skip_client_hints(self) -> None:
        headers = fingerprint.extra_headers({"ua_major": ""})
        self.assertNotIn("Sec-CH-UA", headers)
        self.assertIn("Accept-Language", headers)

    def test_init_script_sets_profile_values(self) -> None:
        script = fingerprint.init_script(self.profile)
        for needle in ("hardwareConcurrency", "deviceMemory", "Google Chrome", "chrome.runtime", "webdriver"):
            self.assertIn(needle, script)
        # 硬件值要落地成具体数字，不能留模板占位
        self.assertIn("var cores = 8;", script)
        self.assertIn("var memory = 16;", script)

    def test_init_script_never_touches_rendering(self) -> None:
        # canvas / webgl / audio 一旦被动过，抖音滑块验证的图就和服务器对不上
        script = fingerprint.init_script(self.profile).lower()
        for forbidden in ("getimagedata", "todataurl", "getchanneldata", "webgl_debug_renderer_info"):
            self.assertNotIn(forbidden, script)

    def test_brands_match_header_version(self) -> None:
        brands = fingerprint.chrome_brand_list("143")
        self.assertEqual(brands[0]["brand"], "Google Chrome")
        self.assertEqual(brands[0]["version"], "143")
        self.assertEqual(fingerprint.sec_ch_ua_header("143").count("143"), 2)


if __name__ == "__main__":
    unittest.main()
