"""Headless tests for annual report navigation, sidebar entry and refresh hooks."""

from __future__ import annotations

import inspect
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.ui import annual_report as annual_ui  # noqa: E402
from galmanager.ui import library as library_ui  # noqa: E402
from galmanager.ui import window as window_ui  # noqa: E402


class _FakeNav:
    def __init__(self) -> None:
        self.added: list = []
        self.pushed: list[str] = []
        self.visible = None

    def add(self, page) -> None:
        self.added.append(page)

    def push_by_tag(self, tag: str) -> None:
        self.pushed.append(tag)
        self.visible = tag

    def get_visible_page(self):
        return self.visible


class _FakeAnnualPage:
    instances: list["_FakeAnnualPage"] = []

    def __init__(self, app) -> None:
        self.app = app
        self.refresh_count = 0
        self.child = object()
        self.__class__.instances.append(self)

    def get_tag(self) -> str:
        return "annual"

    def refresh(self) -> None:
        self.refresh_count += 1

    def get_child(self):
        return self.child


class _StrictNav:
    """Approximate Adw.NavigationView tag/page retention semantics."""

    def __init__(self, root) -> None:
        self.pages: list = [root]
        self.stack: list = [root]
        self.tags: dict[str, object] = {}
        self.handlers: dict[str, object] = {}
        self.duplicate_errors: list[str] = []
        self.removed: list = []
        self.visible = root

    def connect(self, signal: str, callback) -> None:
        self.handlers[signal] = callback

    def add(self, page) -> None:
        tag = page.get_tag()
        if tag:
            existing = self.tags.get(tag)
            if existing is not None and existing is not page:
                self.duplicate_errors.append(tag)
                return
            self.tags[tag] = page
        if page not in self.pages:
            self.pages.append(page)

    def push_by_tag(self, tag: str) -> None:
        page = self.tags.get(tag)
        if page is None:
            return
        self.stack.append(page)
        self.visible = page

    def pop(self) -> None:
        if len(self.stack) <= 1:
            return
        page = self.stack.pop()
        self.visible = self.stack[-1]
        handler = self.handlers.get("popped")
        if handler is not None:
            handler(self, page)

    def remove(self, page) -> None:
        self.removed.append(page)
        if page in self.pages:
            self.pages.remove(page)
        tag = page.get_tag()
        if tag and self.tags.get(tag) is page:
            del self.tags[tag]
        if page in self.stack:
            self.stack.remove(page)
        if self.visible is page:
            self.visible = self.stack[-1] if self.stack else None

    def get_visible_page(self):
        return self.visible


class _RefreshablePage:
    def __init__(self) -> None:
        self.refresh_count = 0

    def refresh(self) -> None:
        self.refresh_count += 1


class ShowAnnualReportTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeAnnualPage.instances.clear()

    def test_show_annual_report_creates_once_and_refreshes(self) -> None:
        nav = _FakeNav()
        fake_window = types.SimpleNamespace(
            app=object(),
            _nav=nav,
            _annual_page=None,
            _motion_level="subtle",
        )
        with mock.patch.object(
            window_ui, "AnnualReportPage", _FakeAnnualPage
        ), mock.patch.object(window_ui, "animate_page_enter") as animate:
            window_ui.MainWindow.show_annual_report(fake_window)
            first = fake_window._annual_page
            self.assertIsInstance(first, _FakeAnnualPage)
            self.assertEqual(nav.added, [first])
            self.assertEqual(nav.pushed, ["annual"])
            self.assertEqual(first.refresh_count, 1)
            animate.assert_called_once_with(first.child, "subtle")

            window_ui.MainWindow.show_annual_report(fake_window)
            self.assertIs(fake_window._annual_page, first)
            self.assertEqual(len(_FakeAnnualPage.instances), 1)
            self.assertEqual(len(nav.added), 1)
            self.assertEqual(first.refresh_count, 2)
            self.assertEqual(nav.pushed, ["annual", "annual"])

    def test_nav_popped_removes_and_clears_annual_reference_only(self) -> None:
        annual = _RefreshablePage()
        stats = object()
        brands = object()
        detail = object()
        nav = mock.Mock()
        fake_window = types.SimpleNamespace(
            _stats_page=stats,
            _brands_page=brands,
            _annual_page=annual,
            _detail_page=detail,
            _detail_page_id=7,
        )
        window_ui.MainWindow._on_nav_popped(fake_window, nav, annual)
        nav.remove.assert_called_once_with(annual)
        self.assertIsNone(fake_window._annual_page)
        self.assertIs(fake_window._stats_page, stats)
        self.assertIs(fake_window._brands_page, brands)
        self.assertIs(fake_window._detail_page, detail)

        window_ui.MainWindow._on_nav_popped(fake_window, nav, stats)
        self.assertIsNone(fake_window._stats_page)
        nav.remove.assert_called_once()

    def test_reentry_after_pop_creates_visible_fresh_page_without_duplicate_tag(
        self,
    ) -> None:
        root = object()
        nav = _StrictNav(root)
        fake_window = types.SimpleNamespace(
            app=object(),
            _nav=nav,
            _annual_page=None,
            _stats_page=None,
            _brands_page=None,
            _detail_page=None,
            _detail_page_id=None,
            _motion_level="off",
        )
        nav.connect(
            "popped",
            lambda target, page: window_ui.MainWindow._on_nav_popped(
                fake_window, target, page
            ),
        )
        with mock.patch.object(
            window_ui, "AnnualReportPage", _FakeAnnualPage
        ), mock.patch.object(window_ui, "animate_page_enter"):
            window_ui.MainWindow.show_annual_report(fake_window)
            first = fake_window._annual_page
            self.assertIs(nav.get_visible_page(), first)
            self.assertEqual(first.refresh_count, 1)

            nav.pop()
            self.assertIsNone(fake_window._annual_page)
            self.assertIs(nav.get_visible_page(), root)
            self.assertNotIn(first, nav.pages)
            self.assertNotIn("annual", nav.tags)

            window_ui.MainWindow.show_annual_report(fake_window)
            second = fake_window._annual_page
            self.assertIsNot(second, first)
            self.assertEqual(nav.duplicate_errors, [])
            self.assertIs(nav.get_visible_page(), second)
            self.assertEqual(second.refresh_count, 1)
            self.assertIn("annual", nav.tags)

            window_ui.MainWindow._refresh_annual_if_visible(fake_window)
            self.assertEqual(second.refresh_count, 2)
            self.assertEqual(first.refresh_count, 1)

    def test_real_navigation_view_reentry_after_pop(self) -> None:
        try:
            import gi

            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from gi.repository import Adw, Gtk

            if not Gtk.init_check():
                raise RuntimeError("display unavailable")
            try:
                Adw.init()
            except Exception:
                pass
        except Exception:
            self.skipTest("GTK display unavailable for real navigation test")

        nav = Adw.NavigationView()
        nav.set_animate_transitions(False)
        root = Adw.NavigationPage(title="游戏库")
        nav.add(root)
        fake_window = types.SimpleNamespace(
            app=types.SimpleNamespace(library=object()),
            _nav=nav,
            _annual_page=None,
            _stats_page=None,
            _brands_page=None,
            _detail_page=None,
            _detail_page_id=None,
            _motion_level="off",
        )
        nav.connect(
            "popped",
            lambda target, page: window_ui.MainWindow._on_nav_popped(
                fake_window, target, page
            ),
        )
        with mock.patch.object(annual_ui, "run_async", lambda *a, **k: None):
            window_ui.MainWindow.show_annual_report(fake_window)
            first = fake_window._annual_page
            self.assertIs(nav.get_visible_page(), first)
            nav.pop()
            self.assertIsNone(fake_window._annual_page)
            self.assertIs(nav.get_visible_page(), root)
            self.assertEqual(nav.get_navigation_stack().get_n_items(), 1)

            window_ui.MainWindow.show_annual_report(fake_window)
            second = fake_window._annual_page
            self.assertIsNot(second, first)
            self.assertIs(nav.get_visible_page(), second)
            self.assertEqual(nav.get_navigation_stack().get_n_items(), 2)
            window_ui.MainWindow._refresh_annual_if_visible(fake_window)
            self.assertTrue(second._report_loading)
            self.assertGreater(second._report_generation, 1)
        # Navigate back so a transient view does not leak between tests.
        nav.pop()

    def test_refresh_annual_only_when_visible(self) -> None:
        page = _RefreshablePage()
        nav = _FakeNav()
        fake_window = types.SimpleNamespace(_annual_page=page, _nav=nav)
        nav.visible = object()
        window_ui.MainWindow._refresh_annual_if_visible(fake_window)
        self.assertEqual(page.refresh_count, 0)

        nav.visible = page
        window_ui.MainWindow._refresh_annual_if_visible(fake_window)
        self.assertEqual(page.refresh_count, 1)

        fake_window._annual_page = None
        window_ui.MainWindow._refresh_annual_if_visible(fake_window)
        self.assertEqual(page.refresh_count, 1)


class RefreshHookTests(unittest.TestCase):
    def test_settings_changed_calls_annual_refresh_hook(self) -> None:
        fake_window = types.SimpleNamespace(
            app=types.SimpleNamespace(motion_level=lambda: "off"),
            apply_motion=mock.Mock(),
            _library=mock.Mock(),
            _refresh_brands_if_visible=mock.Mock(),
            _refresh_annual_if_visible=mock.Mock(),
            _detail_page=None,
            _stats_page=None,
        )
        window_ui.MainWindow.on_settings_changed(fake_window)
        fake_window._refresh_annual_if_visible.assert_called_once_with()

    def test_game_finished_and_save_panel_call_annual_refresh_hook(self) -> None:
        fake_finished = types.SimpleNamespace(
            app=types.SimpleNamespace(
                library=mock.Mock(get_game=lambda _gid: None)
            ),
            _library=mock.Mock(),
            _detail_page=None,
            _detail_page_id=None,
            _stats_page=None,
            _nav=mock.Mock(),
            _refresh_brands_if_visible=mock.Mock(),
            _refresh_annual_if_visible=mock.Mock(),
            toast=mock.Mock(),
            _auto_backup=mock.Mock(),
        )
        result = window_ui.MainWindow._on_game_finished(
            fake_finished, 1, 60, 0
        )
        self.assertFalse(result)
        fake_finished._refresh_annual_if_visible.assert_called_once_with()

        fake_save = types.SimpleNamespace(
            _library=mock.Mock(),
            _refresh_brands_if_visible=mock.Mock(),
            _refresh_annual_if_visible=mock.Mock(),
            _detail_page=None,
            _detail_page_id=None,
            _stats_page=None,
            _nav=types.SimpleNamespace(get_visible_page=lambda: None),
            toast=mock.Mock(),
        )
        window_ui.MainWindow.on_save_panel_changed(fake_save, 1)
        fake_save._refresh_annual_if_visible.assert_called_once_with()

    def test_library_reloaded_refreshes_existing_annual_page(self) -> None:
        annual = _RefreshablePage()
        library = object()
        app = types.SimpleNamespace(
            library=library,
            launcher=types.SimpleNamespace(library=library),
            settings=types.SimpleNamespace(get=lambda _k, _d=None: ""),
            clear_image_caches=mock.Mock(),
            apply_theme=mock.Mock(),
            apply_motion=mock.Mock(),
            client=None,
        )
        fake_window = types.SimpleNamespace(
            app=app,
            _auto_backup=types.SimpleNamespace(library=library),
            _detail_page=None,
            _detail_page_id=None,
            _library=mock.Mock(),
            _brands_page=None,
            _stats_page=None,
            _annual_page=annual,
            _nav=types.SimpleNamespace(get_visible_page=lambda: None),
        )
        window_ui.MainWindow.on_library_reloaded(fake_window)
        self.assertEqual(annual.refresh_count, 1)
        fake_window._library.refresh.assert_called_once_with()


class SidebarEntryTests(unittest.TestCase):
    def test_resolve_symbolic_icon_falls_back_when_missing(self) -> None:
        candidates = library_ui.ANNUAL_NAV_ICONS
        self.assertIn("x-office-calendar-symbolic", candidates)
        self.assertEqual(
            library_ui.resolve_symbolic_icon(
                candidates, has_icon=lambda name: name == "x-office-calendar-symbolic"
            ),
            "x-office-calendar-symbolic",
        )
        self.assertEqual(
            library_ui.resolve_symbolic_icon(
                candidates, has_icon=lambda name: name == "view-list-symbolic"
            ),
            "view-list-symbolic",
        )
        self.assertEqual(
            library_ui.resolve_symbolic_icon(
                candidates,
                fallback="view-list-symbolic",
                has_icon=lambda _name: False,
            ),
            "view-list-symbolic",
        )

        def broken(_name: bool) -> bool:
            raise RuntimeError("theme unavailable")

        self.assertEqual(
            library_ui.resolve_symbolic_icon(
                candidates, fallback="view-list-symbolic", has_icon=broken
            ),
            "view-list-symbolic",
        )

    def test_sidebar_has_annual_report_button_wired_to_window(self) -> None:
        source = inspect.getsource(library_ui.LibraryPage._build_sidebar)
        self.assertIn("年度报告", source)
        self.assertIn("self.app.window.show_annual_report()", source)
        self.assertIn("resolve_symbolic_icon", source)
        self.assertIn("view-list-symbolic", source)
        self.assertIn("show_stats", source)
        self.assertIn("show_preferences", source)

    def test_window_wires_annual_import_and_hooks(self) -> None:
        source = inspect.getsource(window_ui.MainWindow)
        self.assertIn("_annual_page", source)
        self.assertIn("AnnualReportPage", source)
        self.assertIn('push_by_tag("annual")', source)
        self.assertIn("animate_page_enter", source)
        for hook in (
            "_on_game_finished",
            "on_save_panel_changed",
            "on_settings_changed",
            "on_library_reloaded",
        ):
            method_source = inspect.getsource(getattr(window_ui.MainWindow, hook))
            self.assertTrue(
                "_refresh_annual_if_visible" in method_source
                or "annual_page.refresh()" in method_source,
                hook,
            )

    def test_ai_config_save_path_rebuilds_card(self) -> None:
        page = types.SimpleNamespace(
            _report={"year": 2025},
            _ai_error="旧错误",
            _rebuild_ai_card=mock.Mock(),
        )
        annual_ui.AnnualReportPage._on_ai_config_saved(page)
        self.assertEqual(page._ai_error, "")
        page._rebuild_ai_card.assert_called_once_with()
        source = inspect.getsource(annual_ui.AnnualReportPage)
        self.assertIn("on_saved=self._on_ai_config_saved", source)
        self.assertIn("show_preferences", source)


if __name__ == "__main__":
    unittest.main()
