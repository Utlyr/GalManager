"""Annual report page: multi-dimensional charts, AI summary and PDF export."""

from __future__ import annotations

import math
import time
from datetime import date, timedelta

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from .. import annual_ai, annual_pdf, annual_report  # noqa: E402
from ..errors import (  # noqa: E402
    ERR_ANNUAL_AI_CONFIG,
    ERR_ANNUAL_UI,
    GalManagerError,
)
from ..models import format_timestamp  # noqa: E402
from .ai_dialog import AIConfigDialog  # noqa: E402
from .widgets import (  # noqa: E402
    CoverImage,
    clear_container,
    label,
    run_async,
)

WEEKDAY_FALLBACK = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
PERIOD_ORDER = ("凌晨", "上午", "下午", "晚上")
BEST_FIELDS = (
    ("longest_session", "最长单次游玩"),
    ("longest_game", "时长最长游戏"),
    ("most_sessions_game", "游玩次数最多"),
    ("highest_rated_game", "评分最高游戏"),
    ("earliest_session", "最早一次游玩"),
    ("latest_session", "最晚一次游玩"),
)

_HEATMAP_LIGHT = (
    (0.55, 0.47, 0.60, 0.13),
    (1.0, 0.82, 0.89, 0.85),
    (1.0, 0.70, 0.81, 0.90),
    (0.95, 0.50, 0.66, 0.95),
    (0.91, 0.365, 0.541, 1.0),
)
_HEATMAP_DARK = (
    (1.0, 1.0, 1.0, 0.08),
    (0.72, 0.60, 0.98, 0.42),
    (0.98, 0.58, 0.74, 0.62),
    (1.0, 0.64, 0.78, 0.82),
    (1.0, 0.76, 0.86, 1.0),
)


# ---------------------------------------------------------------------------
# Pure helpers (headless-testable)
# ---------------------------------------------------------------------------


def _safe_int(value, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def format_year_label(year) -> str:
    try:
        value = int(year)
    except (TypeError, ValueError, OverflowError):
        return str(year or "—")
    return f"{value} 年"


def default_pdf_filename(year) -> str:
    try:
        value = int(year)
    except (TypeError, ValueError, OverflowError):
        value = int(time.localtime().tm_year)
    return f"GalManager-{value}-年度报告.pdf"


def ensure_pdf_path(path) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    if text.lower().endswith(".pdf"):
        return text
    return text + ".pdf"


def format_annual_duration(seconds) -> str:
    total = max(0, _safe_int(seconds, 0))
    if total <= 0:
        return "0 分钟"
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        if minutes:
            return f"{hours} 小时 {minutes} 分"
        return f"{hours} 小时"
    if minutes:
        return f"{minutes} 分钟"
    return f"{sec} 秒"


def format_ui_error(exc, prefix: str = "年度报告操作失败") -> str:
    fallback = str(prefix or "年度报告操作失败").strip() or "年度报告操作失败"
    if isinstance(exc, GalManagerError):
        message = str(exc.message or "").strip() or fallback
        code = str(exc.error_code or ERR_ANNUAL_UI).strip() or ERR_ANNUAL_UI
        return f"{message}（{code}）"
    text = str(exc or "").strip()
    if text:
        return f"{fallback}：{text}（{ERR_ANNUAL_UI}）"
    return f"{fallback}（{ERR_ANNUAL_UI}）"


def ai_card_state(
    configured: bool,
    cached_text: str = "",
    loading: bool = False,
    error: str = "",
) -> str:
    """Return one of loading/cached/error/unconfigured/idle."""
    if loading:
        return "loading"
    if str(cached_text or "").strip():
        return "cached"
    if str(error or "").strip():
        return "error"
    if not configured:
        return "unconfigured"
    return "idle"


def report_is_empty(report) -> bool:
    if not isinstance(report, dict):
        return True
    overview = report.get("overview")
    overview = overview if isinstance(overview, dict) else {}
    if _safe_int(overview.get("total_seconds"), 0) > 0:
        return False
    if _safe_int(overview.get("session_count"), 0) > 0:
        return False
    if _safe_int(overview.get("games_played"), 0) > 0:
        return False
    if _safe_int(overview.get("active_days"), 0) > 0:
        return False
    for key in ("top_games", "completed_list"):
        values = report.get(key)
        if isinstance(values, (list, tuple)) and values:
            return False
    return True


def normalize_monthly(raw) -> list[dict]:
    by_month: dict[int, dict] = {}
    if isinstance(raw, (list, tuple)):
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            month = _safe_int(item.get("month"), index + 1)
            if 1 <= month <= 12:
                by_month[month] = {
                    "month": month,
                    "seconds": max(0, _safe_int(item.get("seconds"), 0)),
                    "sessions": max(0, _safe_int(item.get("sessions"), 0)),
                }
    return [
        by_month.get(month, {"month": month, "seconds": 0, "sessions": 0})
        for month in range(1, 13)
    ]


def heatmap_level(seconds, max_seconds) -> int:
    sec = max(0, _safe_int(seconds, 0))
    peak = max(0, _safe_int(max_seconds, 0))
    if sec <= 0 or peak <= 0:
        return 0
    ratio = math.log1p(min(sec, peak)) / math.log1p(peak)
    if ratio <= 0.20:
        return 1
    if ratio <= 0.45:
        return 2
    if ratio <= 0.72:
        return 3
    return 4


def heatmap_color(level, dark: bool = False) -> tuple[float, float, float, float]:
    table = _HEATMAP_DARK if dark else _HEATMAP_LIGHT
    index = max(0, min(4, _safe_int(level, 0)))
    return table[index]


def monthly_chart_colors(dark: bool = False) -> dict[str, tuple[float, float, float, float]]:
    if dark:
        return {
            "grid": (1.0, 1.0, 1.0, 0.10),
            "baseline": (1.0, 1.0, 1.0, 0.20),
            "bar": (0.72, 0.63, 1.0, 0.72),
            "bar_top": (1.0, 0.72, 0.83, 0.98),
            "empty": (1.0, 1.0, 1.0, 0.08),
            "text": (0.94, 0.92, 0.98, 0.72),
        }
    return {
        "grid": (0.45, 0.35, 0.50, 0.10),
        "baseline": (0.45, 0.35, 0.50, 0.20),
        "bar": (0.72, 0.63, 1.0, 0.64),
        "bar_top": (0.91, 0.365, 0.541, 1.0),
        "empty": (0.50, 0.45, 0.55, 0.14),
        "text": (0.40, 0.34, 0.45, 0.74),
    }


def format_best_entry(key: str, item) -> tuple[str, str] | None:
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip() or "未命名"
    if key in ("longest_session", "earliest_session", "latest_session"):
        bits = [format_annual_duration(item.get("seconds"))]
        date_text = str(item.get("date") or "").strip()
        if not date_text:
            started = _safe_int(item.get("started_at"), 0)
            if started > 0:
                try:
                    date_text = format_timestamp(started, "%Y-%m-%d")
                except Exception:
                    date_text = ""
        if date_text:
            bits.append(date_text)
        return title, " · ".join(bits)
    if key == "longest_game":
        return title, format_annual_duration(item.get("seconds"))
    if key == "most_sessions_game":
        sessions = max(0, _safe_int(item.get("sessions"), 0))
        detail = f"{sessions} 次 · {format_annual_duration(item.get('seconds'))}"
        return title, detail
    if key == "highest_rated_game":
        rating = _safe_float(item.get("rating"))
        rating_text = f"{rating:.1f}" if rating is not None else "—"
        detail = f"评分 {rating_text} · {format_annual_duration(item.get('seconds'))}"
        return title, detail
    detail = format_annual_duration(item.get("seconds"))
    return title, detail


def ai_summary_meta(entry) -> str:
    if not isinstance(entry, dict):
        return ""
    bits: list[str] = []
    ts = max(0, _safe_int(entry.get("ts"), 0))
    if ts:
        try:
            bits.append(f"生成于 {format_timestamp(ts, '%Y-%m-%d %H:%M')}")
        except Exception:
            pass
    model = str(entry.get("model") or "").strip()
    if model:
        bits.append(f"模型 {model}")
    return " · ".join(bits)


def cached_ai_summary(settings, year) -> dict | None:
    try:
        entry = annual_ai.read_cached_summary(settings, year)
    except Exception:
        return None
    if not isinstance(entry, dict):
        return None
    if not str(entry.get("text") or "").strip():
        return None
    return entry


def is_dialog_cancelled(error) -> bool:
    if error is None:
        return True
    try:
        if isinstance(error, GLib.Error) and error.matches(
            Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED
        ):
            return True
    except Exception:
        pass
    text = str(error).strip().lower()
    return "dismiss" in text or "cancel" in text or "取消" in text


def is_dark_theme() -> bool:
    try:
        manager = Adw.StyleManager.get_default()
        return bool(manager.get_dark())
    except Exception:
        return False


def _pill_button(text: str, primary: bool = False) -> Gtk.Button:
    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    if primary:
        button.add_css_class("suggested-action")
    button.set_valign(Gtk.Align.CENTER)
    return button


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


class AnnualReportPage(Adw.NavigationPage):
    def __init__(self, app) -> None:
        super().__init__(title="年度报告", tag="annual")
        self.app = app

        self._report: dict | None = None
        self._report_year: int | None = None
        self._available_years: list[int] = [int(time.localtime().tm_year)]
        self._selected_year: int | None = self._available_years[0]
        self._report_loading = False
        self._report_error = ""
        self._report_generation = 0

        self._ai_loading = False
        self._ai_error = ""
        self._ai_generation = 0
        self._ai_body: Gtk.Box | None = None

        self._exporting = False
        self._export_generation = 0
        self._cover_generation = 0

        self._updating_years = False
        self._was_attached = False
        self._chart_areas: list[Gtk.DrawingArea] = []
        self._style_manager = None

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title_box.append(
            Adw.WindowTitle(
                title="年度报告",
                subtitle="这一年的 galgame 时光",
            )
        )
        self._year_model = Gtk.StringList.new(
            [format_year_label(self._available_years[0])]
        )
        self._year_dropdown = Gtk.DropDown(model=self._year_model)
        self._year_dropdown.set_tooltip_text("切换统计年份")
        self._year_dropdown.set_valign(Gtk.Align.CENTER)
        self._year_dropdown.set_size_request(112, -1)
        self._year_dropdown.connect("notify::selected", self._on_year_selected)
        title_box.append(self._year_dropdown)
        header.set_title_widget(title_box)

        self._export_button = Gtk.Button(label="导出 PDF")
        self._export_button.set_tooltip_text("导出当前年份的年度报告为 PDF")
        self._export_button.connect("clicked", lambda _b: self.export_pdf())
        self._export_button.set_sensitive(False)
        header.pack_end(self._export_button)

        self._refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self._refresh_button.set_tooltip_text("刷新年度报告")
        self._refresh_button.add_css_class("flat")
        self._refresh_button.connect("clicked", lambda _b: self.refresh())
        header.pack_end(self._refresh_button)

        toolbar.add_top_bar(header)

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._body.set_margin_top(20)
        self._body.set_margin_bottom(32)
        self._body.set_margin_start(22)
        self._body.set_margin_end(22)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1180)
        clamp.set_tightening_threshold(1040)
        clamp.set_child(self._body)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_vexpand(True)
        self._scroller.set_child(clamp)
        toolbar.set_content(self._scroller)
        self.set_child(toolbar)

        try:
            self._style_manager = Adw.StyleManager.get_default()
            self._style_manager.connect("notify::dark", self._on_theme_changed)
        except Exception:
            self._style_manager = None

        try:
            self.connect("notify::root", self._on_root_changed)
        except Exception:
            pass

        self._render_placeholder()

    # ------------------------------------------------------------------
    # lifecycle / year controls
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Reload the currently selected year and available year list."""
        year = self._selected_year
        if year is None:
            year = int(time.localtime().tm_year)
        self._start_report_load(year)

    def _on_root_changed(self, *_args) -> None:
        try:
            root = self.get_root()
        except Exception:
            root = None
        if root is not None:
            self._was_attached = True
        elif self._was_attached:
            self._was_attached = False
            self._report_generation += 1
            self._ai_generation += 1
            self._report_loading = False
            self._ai_loading = False

    def _on_theme_changed(self, *_args) -> None:
        for area in list(self._chart_areas):
            try:
                area.queue_draw()
            except Exception:
                pass

    def _on_year_selected(self, dropdown, _pspec) -> None:
        if self._updating_years:
            return
        try:
            index = dropdown.get_selected()
        except Exception:
            return
        if not (0 <= index < len(self._available_years)):
            return
        year = self._available_years[index]
        if self._report_loading and year == self._selected_year:
            return
        if (
            not self._report_loading
            and self._report is not None
            and self._report_year == year
        ):
            return
        self._selected_year = year
        self._start_report_load(year)

    def _sync_year_dropdown(self) -> None:
        years = list(self._available_years)
        if self._report_year is not None and self._report_year not in years:
            years.append(self._report_year)
        years = sorted(set(years), reverse=True)
        self._available_years = years
        labels = [format_year_label(year) for year in years]
        self._updating_years = True
        try:
            self._year_model = Gtk.StringList.new(labels)
            self._year_dropdown.set_model(self._year_model)
            if self._report_year in years:
                self._year_dropdown.set_selected(years.index(self._report_year))
            else:
                self._year_dropdown.set_selected(0)
        except Exception:
            pass
        finally:
            self._updating_years = False

    def _update_controls(self) -> None:
        if self._refresh_button is not None:
            self._refresh_button.set_sensitive(not self._report_loading)
        if self._export_button is not None:
            self._export_button.set_label("导出中…" if self._exporting else "导出 PDF")
            self._export_button.set_sensitive(
                isinstance(self._report, dict)
                and not self._report_loading
                and not self._exporting
            )

    def _cancel_ai_loading(self) -> None:
        self._ai_generation += 1
        self._ai_loading = False
        self._ai_error = ""

    # ------------------------------------------------------------------
    # report loading (background thread + generation token)
    # ------------------------------------------------------------------
    def _start_report_load(self, year: int) -> None:
        year = max(1970, min(9998, _safe_int(year, int(time.localtime().tm_year))))
        self._report_generation += 1
        token = self._report_generation
        self._selected_year = year
        self._report = None
        self._report_year = None
        self._report_loading = True
        self._report_error = ""
        self._cover_generation += 1
        self._cancel_ai_loading()
        self._ai_body = None
        self._update_controls()
        self._render_loading(year)

        library = self.app.library

        def work():
            return annual_report.build_annual_report(library, year)

        def failed(exc: BaseException) -> None:
            if token != self._report_generation:
                return
            self._report_loading = False
            self._report = None
            self._report_year = None
            self._report_error = format_ui_error(exc, "年度报告加载失败")
            self._render_error_state(self._report_error)
            self._update_controls()

        def done(result) -> None:
            if token != self._report_generation:
                return
            if not isinstance(result, dict):
                failed(
                    GalManagerError(
                        ERR_ANNUAL_UI,
                        "年度报告数据格式异常",
                        stage="annual_report.ui.load",
                        details={"year": year},
                    )
                )
                return
            self._report_loading = False
            self._report_error = ""
            self._report = result
            chosen = _safe_int(result.get("year"), year)
            if not (1970 <= chosen <= 9998):
                chosen = year
            self._report_year = chosen
            self._selected_year = chosen
            raw_years = result.get("available_years")
            years: list[int] = []
            if isinstance(raw_years, (list, tuple)):
                for item in raw_years:
                    value = _safe_int(item, 0)
                    if 1970 <= value <= 9998 and value not in years:
                        years.append(value)
            if chosen not in years:
                years.append(chosen)
            years.sort(reverse=True)
            self._available_years = years
            self._sync_year_dropdown()
            self._render_report()
            self._update_controls()

        run_async(work, done, failed)

    # ------------------------------------------------------------------
    # simple states
    # ------------------------------------------------------------------
    def _render_placeholder(self) -> None:
        if self._body is None:
            return
        clear_container(self._body)
        self._chart_areas = []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(72)
        box.set_margin_bottom(72)
        box.append(
            label(
                "年度报告",
                "section-title",
                xalign=0.5,
            )
        )
        box.append(
            label(
                "正在准备这一年与 Galgame 相遇的时光记录…",
                "small",
                "dim",
                wrap=True,
                xalign=0.5,
            )
        )
        self._body.append(box)

    def _render_loading(self, year: int) -> None:
        if self._body is None:
            return
        clear_container(self._body)
        self._chart_areas = []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(80)
        box.set_margin_bottom(80)
        spinner = Gtk.Spinner()
        spinner.set_size_request(32, 32)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.start()
        box.append(spinner)
        box.append(
            label(
                f"正在整理 {format_year_label(year)}的年度报告…",
                "small",
                "dim",
                wrap=True,
                xalign=0.5,
            )
        )
        self._body.append(box)

    def _render_error_state(self, message: str) -> None:
        if self._body is None:
            return
        clear_container(self._body)
        self._chart_areas = []
        card = self._panel()
        card.set_margin_top(24)
        card.append(label("年度报告加载失败", "section-title"))
        card.append(label(message, "small", "dim", wrap=True, selectable=True))
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        retry = _pill_button("重试", primary=True)
        retry.connect("clicked", lambda _b: self.refresh())
        actions.append(retry)
        card.append(actions)
        self._body.append(card)

    # ------------------------------------------------------------------
    # layout helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _panel() -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("annual-panel")
        card.set_hexpand(True)
        return card

    @staticmethod
    def _panel_header(title: str, subtitle: str = "") -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_label = label(title, "section-title")
        title_label.set_hexpand(True)
        box.append(title_label)
        if subtitle:
            box.append(label(subtitle, "tiny", "dim", wrap=True))
        return box

    @staticmethod
    def _subheading(text: str) -> Gtk.Label:
        return label(text, "annual-subheading")

    @staticmethod
    def _empty_note(text: str) -> Gtk.Label:
        note = label(text, "small", "dim", wrap=True)
        note.add_css_class("annual-empty")
        return note

    def _toast(self, text: str, timeout: int = 4) -> None:
        window = getattr(self.app, "window", None)
        toast_fn = getattr(window, "toast", None) if window is not None else None
        if callable(toast_fn):
            try:
                toast_fn(text, timeout)
            except TypeError:
                try:
                    toast_fn(text)
                except Exception:
                    pass
            except Exception:
                pass

    def _show_error_dialog(self, heading: str, body: str) -> None:
        try:
            dialog = Adw.AlertDialog.new(heading, body)
            dialog.add_response("close", "知道了")
            dialog.set_default_response("close")
            dialog.set_close_response("close")
            parent = None
            try:
                parent = self.get_root()
            except Exception:
                parent = None
            if parent is None:
                parent = getattr(self.app, "window", None)
            if parent is not None:
                dialog.present(parent)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # report assembly
    # ------------------------------------------------------------------
    def _render_report(self) -> None:
        if self._body is None or not isinstance(self._report, dict):
            return
        report = self._report
        self._cover_generation += 1
        self._chart_areas = []
        clear_container(self._body)
        self._body.append(self._build_hero(report))
        self._body.append(self._build_overview(report))
        self._body.append(self._build_monthly_panel(report))
        self._body.append(self._build_rhythm_panel(report))
        self._body.append(self._build_heatmap_panel(report))
        self._body.append(self._build_top_games(report))
        self._body.append(self._build_taste_panel(report))
        self._body.append(self._build_distribution_panel(report))
        self._body.append(self._build_bests_panel(report))
        self._body.append(self._build_ai_card(report))

    def _build_hero(self, report: dict) -> Gtk.Widget:
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hero.add_css_class("annual-hero")
        hero.set_hexpand(True)
        year = _safe_int(report.get("year"), int(time.localtime().tm_year))
        hero.append(label("GALMANAGER · 年度报告", "annual-eyebrow"))
        hero.append(label(f"{year} 年度报告", "annual-hero-title", wrap=True))
        overview = report.get("overview")
        overview = overview if isinstance(overview, dict) else {}
        total = max(0, _safe_int(overview.get("total_seconds"), 0))
        sessions = max(0, _safe_int(overview.get("session_count"), 0))
        subtitle = (
            f"全年游玩 {format_annual_duration(total)} · {sessions} 次游玩"
        )
        hero.append(label(subtitle, "annual-hero-subtitle", wrap=True))

        if report_is_empty(report):
            empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            empty.add_css_class("annual-empty-note")
            empty.append(
                label(
                    f"{year} 年还没有游玩记录，等一段新的故事开始吧。",
                    "small",
                    wrap=True,
                )
            )
            empty.append(
                label(
                    "可以切换其他年份，或导出这份空状态报告留作纪念。",
                    "tiny",
                    "dim",
                    wrap=True,
                )
            )
            hero.append(empty)
            return hero

        bits: list[str] = []
        top_month = _safe_int(report.get("top_month"), 0)
        if 1 <= top_month <= 12:
            bits.append(f"最活跃月份 {top_month} 月")
        top_weekday = str(report.get("top_weekday") or "").strip()
        if top_weekday and top_weekday != "—":
            bits.append(f"最活跃星期 {top_weekday}")
        top_period = str(report.get("top_period") or "").strip()
        if top_period and top_period != "—":
            bits.append(f"最活跃时段 {top_period}")
        if bits:
            hero.append(label(" · ".join(bits), "small", "annual-hero-subtitle", wrap=True))
        return hero

    def _build_overview(self, report: dict) -> Gtk.Widget:
        overview = report.get("overview")
        overview = overview if isinstance(overview, dict) else {}
        metrics = (
            ("年度总时长", format_annual_duration(overview.get("total_seconds")), "tone-pink"),
            ("游玩次数", f"{max(0, _safe_int(overview.get('session_count')))} 次", "tone-lilac"),
            ("游玩游戏", f"{max(0, _safe_int(overview.get('games_played')))} 款", "tone-mint"),
            ("活跃天数", f"{max(0, _safe_int(overview.get('active_days')))} 天", "tone-peach"),
            ("通关游戏", f"{max(0, _safe_int(overview.get('completed_games')))} 款", "tone-pink"),
            ("新增游戏", f"{max(0, _safe_int(overview.get('added_games')))} 款", "tone-lilac"),
            ("收藏游戏", f"{max(0, _safe_int(overview.get('favorite_games')))} 款", "tone-mint"),
        )
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_max_children_per_line(4)
        flow.set_min_children_per_line(2)
        flow.set_column_spacing(10)
        flow.set_row_spacing(10)
        flow.set_valign(Gtk.Align.START)
        flow.set_hexpand(True)
        for caption, value, tone in metrics:
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tile.add_css_class("annual-tile")
            tile.add_css_class(tone)
            tile.set_hexpand(True)
            tile.set_size_request(112, -1)
            tile.append(label(value, "annual-tile-value", wrap=True))
            tile.append(label(caption, "annual-tile-label"))
            flow.append(tile)
        return flow

    def _build_monthly_panel(self, report: dict) -> Gtk.Widget:
        monthly = normalize_monthly(report.get("monthly"))
        values = [item["seconds"] for item in monthly]
        top_month = _safe_int(report.get("top_month"), 0)
        if not (1 <= top_month <= 12) and any(value > 0 for value in values):
            top_month = (
                max(
                    range(12),
                    key=lambda index: (
                        monthly[index]["seconds"],
                        monthly[index]["sessions"],
                    ),
                )
                + 1
            )
        has_data = any(value > 0 for value in values)
        subtitle = (
            f"最活跃月份：{top_month} 月 · 峰值 {format_annual_duration(max(values))}"
            if has_data and 1 <= top_month <= 12
            else "本年度暂无月度游玩数据"
        )
        card = self._panel()
        card.append(self._panel_header("月度趋势", subtitle))
        if has_data:
            area = Gtk.DrawingArea()
            area.set_content_height(170)
            area.set_hexpand(True)
            area.set_draw_func(self._draw_monthly_chart, values, top_month)
            card.append(area)
            self._chart_areas.append(area)
            month_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, homogeneous=True)
            for index in range(12):
                month_label = label(f"{index + 1}月", "tiny", "faint", xalign=0.5)
                month_label.set_hexpand(True)
                if index + 1 == top_month:
                    month_label.remove_css_class("faint")
                    month_label.add_css_class("accent-text")
                month_row.append(month_label)
            card.append(month_row)
        else:
            card.append(
                self._empty_note("本年度暂无月度游玩记录，全年日历还是一片空白。")
            )
        return card

    def _add_bar_rows(
        self,
        container: Gtk.Box,
        rows: list[tuple[str, int, str]],
        tone_class: str = "",
    ) -> None:
        max_value = max((value for _name, value, _text in rows), default=0)
        for name, value, value_text in rows:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name_label = label(str(name), "small", wrap=True)
            name_label.set_hexpand(True)
            head.append(name_label)
            value_label = label(str(value_text), "tiny", "dim")
            value_label.set_valign(Gtk.Align.CENTER)
            head.append(value_label)
            row.append(head)
            bar = Gtk.ProgressBar()
            fraction = (
                max(0.0, min(1.0, value / max_value))
                if max_value > 0 and value > 0
                else 0.0
            )
            bar.set_fraction(fraction)
            bar.add_css_class("annual-bar")
            if tone_class:
                bar.add_css_class(tone_class)
            if value > 0 and value == max_value:
                bar.add_css_class("annual-bar-top")
            row.append(bar)
            container.append(row)

    def _build_rhythm_panel(self, report: dict) -> Gtk.Widget:
        raw_names = report.get("weekday_names")
        names = list(raw_names) if isinstance(raw_names, (list, tuple)) else []
        weekday_names = [
            str(names[i]) if i < len(names) and str(names[i]).strip() else WEEKDAY_FALLBACK[i]
            for i in range(7)
        ]
        raw_weekday = report.get("weekday_seconds")
        weekday_values = (
            list(raw_weekday) if isinstance(raw_weekday, (list, tuple)) else []
        )
        weekday_seconds = [
            max(0, _safe_int(weekday_values[i])) if i < len(weekday_values) else 0
            for i in range(7)
        ]
        raw_period = report.get("period_seconds")
        period = raw_period if isinstance(raw_period, dict) else {}
        period_seconds = [max(0, _safe_int(period.get(name))) for name in PERIOD_ORDER]

        top_weekday = str(report.get("top_weekday") or "—").strip() or "—"
        top_period = str(report.get("top_period") or "—").strip() or "—"
        card = self._panel()
        card.append(
            self._panel_header(
                "活跃节奏",
                f"最活跃星期：{top_weekday} · 最活跃时段：{top_period}",
            )
        )
        if not any(weekday_seconds) and not any(period_seconds):
            card.append(self._empty_note("本年度暂无星期或时段分布数据。"))
            return card

        card.append(self._subheading("星期分布"))
        weekday_rows = [
            (
                weekday_names[i],
                weekday_seconds[i],
                format_annual_duration(weekday_seconds[i]),
            )
            for i in range(7)
        ]
        self._add_bar_rows(card, weekday_rows, "annual-bar-lavender")

        card.append(self._subheading("时段分布"))
        period_rows = [
            (PERIOD_ORDER[i], period_seconds[i], format_annual_duration(period_seconds[i]))
            for i in range(len(PERIOD_ORDER))
        ]
        self._add_bar_rows(card, period_rows, "annual-bar-mint")
        return card

    def _build_heatmap_panel(self, report: dict) -> Gtk.Widget:
        year = _safe_int(report.get("year"), int(time.localtime().tm_year))
        if not (1970 <= year <= 9998):
            year = int(time.localtime().tm_year)
        daily = report.get("daily")
        daily = daily if isinstance(daily, dict) else {}
        overview = report.get("overview")
        overview = overview if isinstance(overview, dict) else {}
        active_days = max(0, _safe_int(overview.get("active_days"), 0))
        if active_days <= 0:
            active_days = sum(
                1 for value in daily.values() if _safe_int(value, 0) > 0
            )
        subtitle = (
            f"全年活跃 {active_days} 天 · 颜色越深表示当日游玩时间越长"
            if active_days > 0
            else "本年度暂无每日游玩数据，热力图保持空白"
        )
        card = self._panel()
        card.append(self._panel_header("年度日历热力图", subtitle))

        area = Gtk.DrawingArea()
        area.set_content_height(142)
        area.set_hexpand(True)
        area.set_draw_func(self._draw_heatmap, year, daily)
        card.append(area)
        self._chart_areas.append(area)

        legend = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        legend.set_halign(Gtk.Align.END)
        legend.set_valign(Gtk.Align.CENTER)
        legend.append(label("少", "tiny", "faint"))
        for level in range(5):
            swatch = Gtk.Box()
            swatch.add_css_class("annual-swatch")
            swatch.add_css_class(f"annual-swatch-{level}")
            swatch.set_valign(Gtk.Align.CENTER)
            swatch.set_size_request(12, 10)
            legend.append(swatch)
        legend.append(label("多", "tiny", "faint"))
        card.append(legend)
        return card

    def _cover_widget(self, cover_path, seed: str) -> CoverImage:
        cover = CoverImage(44, 62, 8, seed=seed)
        path = str(cover_path or "").strip()
        if not path:
            return cover
        thumb_fn = getattr(self.app, "cover_thumbnail", None)
        if not callable(thumb_fn):
            return cover
        generation = self._cover_generation

        def deliver(texture, cover=cover, generation=generation) -> None:
            if generation != self._cover_generation:
                return
            if texture is None:
                return
            try:
                cover.set_texture(texture)
            except Exception:
                pass

        try:
            texture = thumb_fn(path, deliver)
        except Exception:
            texture = None
        if texture is not None:
            try:
                cover.set_texture(texture)
            except Exception:
                pass
        return cover

    def _build_top_games(self, report: dict) -> Gtk.Widget:
        raw_games = report.get("top_games")
        games = [
            item for item in raw_games if isinstance(item, dict)
        ] if isinstance(raw_games, (list, tuple)) else []
        card = self._panel()
        subtitle = (
            f"共 {len(games)} 款 · 按年度游玩时长排序"
            if games
            else "本年度还没有游玩记录"
        )
        card.append(self._panel_header("年度 Top 游戏", subtitle))
        if not games:
            card.append(
                self._empty_note("本年度暂无游玩记录，期待新的一年与更多故事相遇。")
            )
            return card

        window = getattr(self.app, "window", None)
        show_detail = getattr(window, "show_detail", None) if window is not None else None
        for index, item in enumerate(games):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("annual-rank-row")
            row.set_hexpand(True)

            rank = label(str(index + 1), "annual-rank-index", xalign=0.5)
            rank.set_valign(Gtk.Align.CENTER)
            row.append(rank)

            game_id = _safe_int(item.get("game_id"), 0)
            title = str(item.get("title") or "").strip() or "未命名"
            seed = str(game_id) if game_id else title
            row.append(self._cover_widget(item.get("cover_path"), seed))

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            text_box.set_hexpand(True)
            text_box.set_valign(Gtk.Align.CENTER)
            title_label = label(title, "card-title", lines=1, max_chars=42)
            title_label.set_tooltip_text(title)
            text_box.append(title_label)

            seconds = max(0, _safe_int(item.get("seconds"), 0))
            sessions = max(0, _safe_int(item.get("sessions"), 0))
            bits = [
                format_annual_duration(seconds),
                f"{sessions} 次",
            ]
            rating = _safe_float(item.get("rating"))
            if rating is not None:
                bits.append(f"评分 {rating:.1f}")
            brand = str(item.get("brand") or "").strip()
            if brand:
                bits.append(brand)
            text_box.append(label(" · ".join(bits), "tiny", "dim", wrap=True))
            row.append(text_box)

            if callable(show_detail) and game_id:
                try:
                    gesture = Gtk.GestureClick()
                    gesture.connect(
                        "released",
                        lambda _g, _n, _x, _y, gid=game_id: show_detail(gid),
                    )
                    row.add_controller(gesture)
                except Exception:
                    pass
            card.append(row)
        return card

    def _build_taste_panel(self, report: dict) -> Gtk.Widget:
        card = self._panel()
        card.append(self._panel_header("品牌与口味", "按年度游玩时长加权汇总"))

        raw_brands = report.get("brands")
        brands = [
            item for item in raw_brands if isinstance(item, dict)
        ] if isinstance(raw_brands, (list, tuple)) else []
        card.append(self._subheading("品牌分布"))
        if brands:
            brand_rows = []
            for item in brands:
                name = str(item.get("name") or "未知品牌").strip() or "未知品牌"
                seconds = max(0, _safe_int(item.get("seconds"), 0))
                count = max(0, _safe_int(item.get("games"), 0))
                brand_rows.append(
                    (
                        name,
                        seconds,
                        f"{format_annual_duration(seconds)} · {count} 款",
                    )
                )
            self._add_bar_rows(card, brand_rows, "annual-bar-peach")
        else:
            card.append(
                self._empty_note("本年度暂无品牌分布数据（游戏可能缺少品牌元数据）。")
            )

        raw_tags = report.get("tags")
        tags = [
            item for item in raw_tags if isinstance(item, dict)
        ] if isinstance(raw_tags, (list, tuple)) else []
        card.append(self._subheading("标签分布"))
        if tags:
            tag_rows = []
            for item in tags:
                name = str(
                    item.get("label") or item.get("name") or "未知标签"
                ).strip() or "未知标签"
                seconds = max(0, _safe_int(item.get("seconds"), 0))
                count = max(0, _safe_int(item.get("games"), 0))
                tag_rows.append(
                    (
                        name,
                        seconds,
                        f"{format_annual_duration(seconds)} · {count} 款",
                    )
                )
            self._add_bar_rows(card, tag_rows, "annual-bar-lavender")
        else:
            card.append(
                self._empty_note("本年度暂无标签分布数据（游戏可能缺少标签元数据）。")
            )
        return card

    def _build_distribution_panel(self, report: dict) -> Gtk.Widget:
        raw_dist = report.get("duration_distribution")
        items = [
            item for item in raw_dist if isinstance(item, dict)
        ] if isinstance(raw_dist, (list, tuple)) else []
        card = self._panel()
        card.append(
            self._panel_header("单次游玩时长分布", "按当年已结束的游玩次数统计")
        )
        rows: list[tuple[str, int, str]] = []
        total_count = 0
        for item in items:
            name = str(item.get("label") or "未知区间").strip() or "未知区间"
            count = max(0, _safe_int(item.get("count"), 0))
            seconds = max(0, _safe_int(item.get("seconds"), 0))
            total_count += count
            rows.append(
                (
                    name,
                    count,
                    f"{count} 次 · {format_annual_duration(seconds)}",
                )
            )
        if not rows or total_count <= 0:
            card.append(self._empty_note("本年度暂无单次游玩时长分布数据。"))
            return card
        self._add_bar_rows(card, rows, "annual-bar-mint")
        return card

    def _build_bests_panel(self, report: dict) -> Gtk.Widget:
        card = self._panel()
        card.append(self._panel_header("年度之最与通关", "这一年的高光时刻"))

        bests = report.get("bests")
        bests = bests if isinstance(bests, dict) else {}
        entries: list[tuple[str, str, str]] = []
        for key, caption in BEST_FIELDS:
            formatted = format_best_entry(key, bests.get(key))
            if formatted is None:
                continue
            title, detail = formatted
            entries.append((caption, title, detail))
        card.append(self._subheading("年度之最"))
        if entries:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_homogeneous(True)
            flow.set_max_children_per_line(2)
            flow.set_min_children_per_line(1)
            flow.set_column_spacing(10)
            flow.set_row_spacing(10)
            flow.set_hexpand(True)
            for caption, title, detail in entries:
                tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                tile.add_css_class("annual-best-tile")
                tile.set_hexpand(True)
                tile.set_size_request(140, -1)
                tile.append(label(caption, "tiny", "dim"))
                title_label = label(title, "annual-best-title", wrap=True)
                tile.append(title_label)
                if detail:
                    tile.append(label(detail, "tiny", "dim", wrap=True))
                flow.append(tile)
            card.append(flow)
        else:
            card.append(self._empty_note("本年度暂无年度之最数据。"))

        raw_completed = report.get("completed_list")
        completed = [
            item for item in raw_completed if isinstance(item, dict)
        ] if isinstance(raw_completed, (list, tuple)) else []
        card.append(self._subheading(f"通关列表（{len(completed)}）"))
        if completed:
            for item in completed:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.add_css_class("annual-completed-row")
                title = str(item.get("title") or "").strip() or "未命名"
                title_label = label(title, "small", wrap=True)
                title_label.set_hexpand(True)
                row.append(title_label)
                date_text = str(item.get("date") or "").strip()
                if not date_text:
                    completed_at = _safe_int(item.get("completed_at"), 0)
                    if completed_at > 0:
                        try:
                            date_text = format_timestamp(completed_at, "%Y-%m-%d")
                        except Exception:
                            date_text = ""
                date_label = label(date_text or "—", "tiny", "dim")
                date_label.set_valign(Gtk.Align.CENTER)
                row.append(date_label)
                card.append(row)
        else:
            card.append(self._empty_note("本年度暂无通关记录。"))
        return card

    # ------------------------------------------------------------------
    # charts (Cairo, theme-aware)
    # ------------------------------------------------------------------
    @staticmethod
    def _rounded_rect(cr, x: float, y: float, width: float, height: float, radius: float) -> None:
        width = max(0.0, width)
        height = max(0.0, height)
        radius = max(0.0, min(radius, width / 2.0, height / 2.0))
        if radius <= 0:
            cr.rectangle(x, y, width, height)
            return
        cr.new_sub_path()
        cr.arc(x + width - radius, y + radius, radius, -math.pi / 2.0, 0.0)
        cr.arc(x + width - radius, y + height - radius, radius, 0.0, math.pi / 2.0)
        cr.arc(x + radius, y + height - radius, radius, math.pi / 2.0, math.pi)
        cr.arc(x + radius, y + radius, radius, math.pi, 3.0 * math.pi / 2.0)
        cr.close_path()

    @staticmethod
    def _draw_cairo_text(
        cr,
        text: str,
        x: float,
        y: float,
        size: float,
        rgba: tuple[float, float, float, float],
    ) -> None:
        try:
            layout = PangoCairo.create_layout(cr)
            desc = Pango.FontDescription()
            desc.set_family("sans-serif")
            desc.set_absolute_size(max(1.0, float(size)) * Pango.SCALE)
            layout.set_font_description(desc)
            layout.set_text(str(text), -1)
            cr.save()
            cr.set_source_rgba(*rgba)
            cr.move_to(x, y)
            PangoCairo.show_layout(cr, layout)
            cr.restore()
        except Exception:
            pass

    @classmethod
    def _draw_monthly_chart(
        cls,
        _area,
        cr,
        width: int,
        height: int,
        values: list[int],
        top_month: int,
    ) -> None:
        if width <= 0 or height <= 0:
            return
        dark = is_dark_theme()
        colors = monthly_chart_colors(dark)
        count = 12
        left = 6.0
        right = 6.0
        top = 10.0
        bottom = 8.0
        plot_w = max(1.0, width - left - right)
        plot_h = max(1.0, height - top - bottom)
        base_y = height - bottom

        cr.save()
        cr.set_line_width(1.0)
        for frac in (0.25, 0.5, 0.75, 1.0):
            gy = base_y - plot_h * frac + 0.5
            cr.set_source_rgba(*colors["grid"])
            cr.move_to(left, gy)
            cr.line_to(width - right, gy)
            cr.stroke()
        cr.set_source_rgba(*colors["baseline"])
        cr.set_line_width(1.2)
        cr.move_to(left, base_y + 0.5)
        cr.line_to(width - right, base_y + 0.5)
        cr.stroke()

        slot = plot_w / count
        gap = max(2.0, min(8.0, slot * 0.28))
        bar_w = max(2.0, slot - gap)
        max_value = max(values) if values else 0
        for index in range(count):
            value = max(0, _safe_int(values[index])) if index < len(values) else 0
            x = left + index * slot + gap / 2.0
            if value <= 0 or max_value <= 0:
                cr.set_source_rgba(*colors["empty"])
                cls._rounded_rect(cr, x, base_y - 3.0, bar_w, 3.0, 1.5)
                cr.fill()
                continue
            bar_h = max(4.0, (value / max_value) * plot_h)
            y = base_y - bar_h
            is_top = index + 1 == top_month
            cr.set_source_rgba(*(colors["bar_top"] if is_top else colors["bar"]))
            cls._rounded_rect(cr, x, y, bar_w, bar_h, min(4.0, bar_w / 2.0))
            cr.fill()
        cr.restore()

    @classmethod
    def _draw_heatmap(
        cls,
        _area,
        cr,
        width: int,
        height: int,
        year: int,
        daily: dict,
    ) -> None:
        if width <= 0 or height <= 0:
            return
        dark = is_dark_theme()
        colors = monthly_chart_colors(dark)
        try:
            first_day = date(int(year), 1, 1)
            next_year = date(int(year) + 1, 1, 1)
            day_count = (next_year - first_day).days
        except Exception:
            first_day = date(int(time.localtime().tm_year), 1, 1)
            next_year = date(first_day.year + 1, 1, 1)
            day_count = (next_year - first_day).days
            year = first_day.year

        daily_map = daily if isinstance(daily, dict) else {}
        values: list[int] = []
        for index in range(day_count):
            current = first_day + timedelta(days=index)
            values.append(max(0, _safe_int(daily_map.get(current.isoformat()), 0)))
        max_day = max(values) if values else 0
        offset = first_day.weekday()
        columns = max(1, (offset + day_count + 6) // 7)

        left = 4.0
        right = 4.0
        top = 18.0
        bottom = 4.0
        avail_w = max(1.0, width - left - right)
        avail_h = max(1.0, height - top - bottom)
        approx_gap = 1.4
        cell = min(
            (avail_w - approx_gap * (columns - 1)) / columns,
            (avail_h - approx_gap * 6) / 7.0,
            14.0,
        )
        cell = max(2.0, cell)
        gap = max(1.0, min(2.0, cell * 0.16))
        grid_w = columns * cell + (columns - 1) * gap
        start_x = left + max(0.0, (avail_w - grid_w) / 2.0)
        grid_y = top

        cr.save()
        if cell >= 4.5:
            last_col = -2
            for month in range(1, 13):
                try:
                    month_start = date(int(year), month, 1)
                except Exception:
                    break
                day_index = (month_start - first_day).days
                column = (offset + day_index) // 7
                if column == last_col or column >= columns:
                    continue
                last_col = column
                cls._draw_cairo_text(
                    cr,
                    str(month),
                    start_x + column * (cell + gap),
                    top - 13.0,
                    8.0,
                    colors["text"],
                )

        for index, seconds in enumerate(values):
            column = (offset + index) // 7
            row = (offset + index) % 7
            if column >= columns:
                continue
            level = heatmap_level(seconds, max_day)
            rgba = heatmap_color(level, dark)
            x = start_x + column * (cell + gap)
            y = grid_y + row * (cell + gap)
            cr.set_source_rgba(*rgba)
            cls._rounded_rect(cr, x, y, cell, cell, min(2.0, cell * 0.25))
            cr.fill()
        cr.restore()

    # ------------------------------------------------------------------
    # AI summary card
    # ------------------------------------------------------------------
    def _build_ai_card(self, report: dict) -> Gtk.Widget:
        del report
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("ai-card")
        card.add_css_class("annual-ai-card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon_wrap = Gtk.Box()
        icon_wrap.add_css_class("ai-icon")
        icon_wrap.set_size_request(30, 30)
        icon_wrap.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        icon.set_pixel_size(16)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        icon_wrap.append(icon)
        header.append(icon_wrap)

        title = label("AI 年度总结", "section-title")
        title.set_hexpand(True)
        title.set_valign(Gtk.Align.CENTER)
        header.append(title)

        config_button = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
        config_button.set_tooltip_text("配置 AI 接口")
        config_button.add_css_class("flat")
        config_button.set_valign(Gtk.Align.CENTER)
        config_button.connect("clicked", lambda _b: self._open_ai_config())
        header.append(config_button)
        card.append(header)

        self._ai_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._ai_body.set_margin_top(10)
        card.append(self._ai_body)
        self._rebuild_ai_card()
        return card

    def _rebuild_ai_card(self) -> None:
        body = self._ai_body
        if body is None:
            return
        clear_container(body)
        report = self._report
        if not isinstance(report, dict):
            body.append(label("等待年度报告加载完成。", "small", "dim", wrap=True))
            return

        year = _safe_int(report.get("year"), int(time.localtime().tm_year))
        settings = getattr(self.app, "settings", None)
        configured = False
        missing: list[str] = []
        model = ""
        if settings is not None:
            try:
                configured = annual_ai.is_ai_configured(settings)
                if not configured:
                    missing = annual_ai.missing_ai_config_fields(settings)
                else:
                    model = str(annual_ai.read_ai_config(settings)[1] or "").strip()
            except Exception:
                configured = False

        cached = None
        cache_error = ""
        if settings is not None:
            try:
                cached = annual_ai.read_cached_summary(settings, year)
            except Exception as exc:
                cache_error = format_ui_error(exc, "AI 缓存读取失败")
        cached_text = (
            str(cached.get("text") or "").strip()
            if isinstance(cached, dict)
            else ""
        )
        error_text = cache_error or self._ai_error
        state = ai_card_state(
            configured=configured,
            cached_text=cached_text,
            loading=self._ai_loading,
            error=error_text,
        )

        if configured:
            caption = (
                f"模型 {model} · 仅上传年度汇总与公开游戏信息"
                if model
                else "仅上传年度汇总与公开游戏信息"
            )
        else:
            if missing:
                caption = f"尚未配置 AI 接口（缺少 {'、'.join(missing)}）"
            else:
                caption = "尚未配置 AI 接口"
        body.append(label(caption, "tiny", "dim", wrap=True))

        if state == "loading":
            loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            loading.add_css_class("ai-loading")
            spinner = Gtk.Spinner()
            spinner.set_valign(Gtk.Align.CENTER)
            spinner.start()
            loading.append(spinner)
            message = label(
                f"AI 正在回顾 {format_year_label(year)}的足迹，撰写年度总结…",
                "small",
                "dim",
                wrap=True,
            )
            message.set_hexpand(True)
            loading.append(message)
            body.append(loading)
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            busy = _pill_button("生成中…", primary=True)
            busy.set_sensitive(False)
            actions.append(busy)
            body.append(actions)
            return

        if state == "cached":
            result = label(cached_text, "ai-result", wrap=True, selectable=True)
            result.set_xalign(0.0)
            result.set_hexpand(True)
            body.append(result)
            meta_bits: list[str] = []
            meta = ai_summary_meta(cached)
            if meta:
                meta_bits.append(meta)
            try:
                current_signature = annual_ai.build_summary_signature(
                    annual_ai.build_annual_profile(report)
                )
                old_signature = str(cached.get("signature") or "")
                if old_signature and old_signature != current_signature:
                    meta_bits.append("年度数据已变化，可重新生成")
            except Exception:
                pass
            if meta_bits:
                body.append(label(" · ".join(meta_bits), "tiny", "faint", wrap=True))
            if error_text:
                error_label = label(
                    error_text, "small", "error", wrap=True, selectable=True
                )
                error_label.add_css_class("ai-error")
                body.append(error_label)
            if not configured:
                body.append(
                    label(
                        "AI 接口尚未配置，当前显示的是已缓存的总结；配置后可重新生成。",
                        "small",
                        "dim",
                        wrap=True,
                    )
                )

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            if configured:
                regenerate = _pill_button("重新生成", primary=True)
                regenerate.connect("clicked", lambda _b: self._start_ai_generation())
                actions.append(regenerate)
            else:
                configure = _pill_button("配置 AI 接口", primary=True)
                configure.connect("clicked", lambda _b: self._open_ai_config())
                actions.append(configure)
                prefs = _pill_button("打开设置")
                prefs.connect("clicked", lambda _b: self._open_preferences())
                actions.append(prefs)
            copy_button = _pill_button("复制")
            copy_button.connect("clicked", lambda _b, value=cached_text: self._copy_ai_text(value))
            actions.append(copy_button)
            body.append(actions)
            body.append(label("内容由 AI 生成，仅供参考。", "tiny", "faint", wrap=True))
            return

        if state == "error":
            error_label = label(
                error_text, "small", "error", wrap=True, selectable=True
            )
            error_label.add_css_class("ai-error")
            body.append(error_label)
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            if configured:
                retry = _pill_button("重试", primary=True)
                retry.connect("clicked", lambda _b: self._start_ai_generation())
                actions.append(retry)
            else:
                configure = _pill_button("配置 AI 接口", primary=True)
                configure.connect("clicked", lambda _b: self._open_ai_config())
                actions.append(configure)
                prefs = _pill_button("打开设置")
                prefs.connect("clicked", lambda _b: self._open_preferences())
                actions.append(prefs)
            body.append(actions)
            return

        if state == "unconfigured":
            body.append(
                label(
                    "配置 AI 接口后，可基于年度汇总数据生成专属中文年度总结。"
                    "只上传白名单统计字段与公开游戏信息，不上传本地路径、备注或密钥，"
                    "报告展示与 PDF 导出不受影响。",
                    "small",
                    "dim",
                    wrap=True,
                )
            )
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            configure = _pill_button("配置 AI 接口", primary=True)
            configure.connect("clicked", lambda _b: self._open_ai_config())
            actions.append(configure)
            prefs = _pill_button("打开设置")
            prefs.connect("clicked", lambda _b: self._open_preferences())
            actions.append(prefs)
            body.append(actions)
            return

        body.append(
            label(
                f"还没有为 {format_year_label(year)}生成年度总结。"
                "AI 会基于这一年的汇总数据，写一篇有数据依据的回顾。",
                "small",
                "dim",
                wrap=True,
            )
        )
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        start = _pill_button("生成年度总结", primary=True)
        start.connect("clicked", lambda _b: self._start_ai_generation())
        actions.append(start)
        body.append(actions)

    def _open_ai_config(self) -> None:
        try:
            dialog = AIConfigDialog(self.app, on_saved=self._on_ai_config_saved)
            parent = getattr(self.app, "window", None)
            if parent is None:
                parent = self
            dialog.present(parent)
        except Exception as exc:
            self._toast(format_ui_error(exc, "打开 AI 配置失败"), 5)

    def _on_ai_config_saved(self) -> None:
        if isinstance(self._report, dict):
            self._ai_error = ""
            self._rebuild_ai_card()

    def _open_preferences(self) -> None:
        window = getattr(self.app, "window", None)
        show_preferences = (
            getattr(window, "show_preferences", None) if window is not None else None
        )
        if callable(show_preferences):
            try:
                show_preferences()
                return
            except Exception as exc:
                self._toast(format_ui_error(exc, "打开设置失败"), 5)
                return
        self._toast("请前往设置页配置 AI 接口", 4)

    def _copy_ai_text(self, text: str) -> None:
        value = str(text or "")
        if not value:
            return
        try:
            display = Gdk.Display.get_default()
            if display is None:
                self._toast("无法访问剪贴板", 4)
                return
            clipboard = display.get_clipboard()
            clipboard.set(value)
            self._toast("已复制 AI 年度总结", 3)
        except Exception as exc:
            self._toast(format_ui_error(exc, "复制失败"), 5)

    def _start_ai_generation(self) -> None:
        if self._ai_loading:
            return
        report = self._report
        if not isinstance(report, dict):
            return
        year = _safe_int(report.get("year"), self._report_year or 0)
        settings = getattr(self.app, "settings", None)
        if settings is None:
            self._ai_error = format_ui_error(
                GalManagerError(
                    ERR_ANNUAL_UI,
                    "无法读取设置，AI 年度总结暂不可用",
                    stage="annual_report.ui.ai",
                ),
                "AI 年度总结生成失败",
            )
            self._rebuild_ai_card()
            return
        try:
            base_url, model, api_key = annual_ai.require_ai_config(settings)
        except GalManagerError as exc:
            if exc.error_code == ERR_ANNUAL_AI_CONFIG:
                self._open_ai_config()
            else:
                self._ai_error = format_ui_error(exc, "AI 年度总结生成失败")
                self._rebuild_ai_card()
            return
        except Exception as exc:
            self._ai_error = format_ui_error(exc, "AI 年度总结生成失败")
            self._rebuild_ai_card()
            return

        self._ai_loading = True
        self._ai_error = ""
        self._ai_generation += 1
        token = self._ai_generation
        self._rebuild_ai_card()

        snapshot_report = report

        def work():
            text = annual_ai.generate_summary(
                snapshot_report, base_url, model, api_key
            )
            profile = annual_ai.build_annual_profile(snapshot_report)
            signature = annual_ai.build_summary_signature(profile)
            return {"text": text, "model": model, "signature": signature}

        def done(result) -> None:
            if token != self._ai_generation:
                return
            if (
                not isinstance(self._report, dict)
                or _safe_int(self._report.get("year"), 0) != year
            ):
                return
            self._ai_loading = False
            self._ai_error = ""
            try:
                if not isinstance(result, dict):
                    raise GalManagerError(
                        ERR_ANNUAL_UI,
                        "AI 年度总结结果格式异常",
                        stage="annual_report.ui.ai",
                    )
                text = str(result.get("text") or "").strip()
                signature = str(result.get("signature") or "")
                result_model = str(result.get("model") or model)
                annual_ai.save_cached_summary(
                    settings,
                    year,
                    text,
                    result_model,
                    signature,
                    ts=int(time.time()),
                )
            except Exception as exc:
                self._ai_error = format_ui_error(exc, "AI 年度总结保存失败")
            self._rebuild_ai_card()

        def failed(exc: BaseException) -> None:
            if token != self._ai_generation:
                return
            self._ai_loading = False
            self._ai_error = format_ui_error(exc, "AI 年度总结生成失败")
            self._rebuild_ai_card()

        run_async(work, done, failed)

    # ------------------------------------------------------------------
    # PDF export
    # ------------------------------------------------------------------
    def export_pdf(self) -> None:
        """Ask for a target path and export the loaded report to PDF."""
        if self._exporting:
            return
        report = self._report
        if not isinstance(report, dict):
            self._toast("年度报告尚未加载完成，请稍后再导出", 4)
            return
        year = _safe_int(report.get("year"), self._report_year or int(time.localtime().tm_year))
        dialog = Gtk.FileDialog()
        dialog.set_title("导出年度报告 PDF")
        dialog.set_initial_name(default_pdf_filename(year))
        try:
            pdf_filter = Gtk.FileFilter()
            pdf_filter.set_name("PDF 文档")
            pdf_filter.add_pattern("*.pdf")
            try:
                pdf_filter.add_mime_type("application/pdf")
            except Exception:
                pass
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(pdf_filter)
            dialog.set_filters(filters)
            dialog.set_default_filter(pdf_filter)
        except Exception:
            pass

        def finish(dlg, result) -> None:
            try:
                file = dlg.save_finish(result)
            except GLib.Error as exc:
                if is_dialog_cancelled(exc):
                    return
                self._toast(format_ui_error(exc, "选择 PDF 保存路径失败"), 5)
                return
            except Exception as exc:
                if is_dialog_cancelled(exc):
                    return
                self._toast(format_ui_error(exc, "选择 PDF 保存路径失败"), 5)
                return
            if file is None:
                return
            path = ""
            try:
                path = str(file.get_path() or "")
            except Exception:
                path = ""
            if not path:
                try:
                    uri = str(file.get_uri() or "")
                    if uri.startswith("file://"):
                        path = str(GLib.filename_from_uri(uri)[0])
                except Exception:
                    path = ""
            path = ensure_pdf_path(path)
            if not path:
                self._toast("未选择有效的保存路径", 5)
                return
            self._start_pdf_export(report, year, path)

        parent = None
        try:
            parent = self.get_root()
        except Exception:
            parent = None
        if parent is None:
            parent = getattr(self.app, "window", None)
        try:
            dialog.save(parent, None, finish)
        except Exception as exc:
            self._toast(format_ui_error(exc, "打开保存对话框失败"), 5)

    def _start_pdf_export(self, report: dict, year: int, target_path: str) -> None:
        if self._exporting:
            return
        settings = getattr(self.app, "settings", None)
        ai_summary = cached_ai_summary(settings, year) if settings is not None else None
        self._exporting = True
        self._export_generation += 1
        token = self._export_generation
        self._update_controls()

        def work():
            return annual_pdf.export_annual_pdf(
                report,
                target_path,
                ai_summary=ai_summary,
            )

        def done(result) -> None:
            if token != self._export_generation:
                return
            self._exporting = False
            self._update_controls()
            path_text = str(result) if result else target_path
            self._toast(f"已导出年度报告 PDF：{path_text}", 6)

        def failed(exc: BaseException) -> None:
            if token != self._export_generation:
                return
            self._exporting = False
            self._update_controls()
            message = format_ui_error(exc, "PDF 导出失败")
            self._toast(message, 6)
            self._show_error_dialog("PDF 导出失败", message)

        run_async(work, done, failed)
