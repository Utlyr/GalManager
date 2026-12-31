"""Annual report PDF export service (GTK-free, Cairo + Pango).

Renders a multi-page A4 pastel report from the dict produced by
:func:`galmanager.annual_report.build_annual_report`.  The renderer only uses
pycairo and Pango/PangoCairo; optional cover thumbnails are decoded through
GdkPixbuf's headless Pixbuf API and silently degrade to pastel placeholders
when anything goes wrong.
"""

from __future__ import annotations

import io
import math
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")

from gi.repository import Pango, PangoCairo  # noqa: E402

from .errors import (  # noqa: E402
    ERR_ANNUAL_PDF_RENDER,
    ERR_ANNUAL_PDF_WRITE,
    GalManagerError,
)

# A4 in PDF points (1 pt = 1/72 inch).
PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0
MARGIN_X = 44.0
MARGIN_TOP = 46.0
MARGIN_BOTTOM = 46.0
CONTENT_WIDTH = PAGE_WIDTH - 2.0 * MARGIN_X
CONTENT_BOTTOM = PAGE_HEIGHT - MARGIN_BOTTOM

WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
PERIOD_NAMES = ("凌晨", "上午", "下午", "晚上")

FONT_CANDIDATES = (
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Droid Sans Fallback",
    "Microsoft YaHei",
    "PingFang SC",
    "AR PL UMing CN",
)

# Pastel palette shared with the app's gm_* tokens, tuned for a white PDF page
# (theme independent: the PDF always paints its own light pastel surfaces).
INK = (0.22, 0.16, 0.26)
MUTED = (0.47, 0.41, 0.52)
PAGE_BG = (1.0, 0.995, 0.992)
PINK = (1.0, 0.561, 0.671)
ROSE = (0.91, 0.365, 0.541)
LAVENDER = (0.722, 0.631, 1.0)
LAVENDER_DARK = (0.54, 0.44, 0.86)
MINT = (0.482, 0.847, 0.753)
MINT_DARK = (0.23, 0.62, 0.53)
PEACH = (1.0, 0.702, 0.541)
PEACH_DARK = (0.86, 0.47, 0.25)

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s*")


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def _render_error(
    message: str,
    *,
    stage: str = "annual_pdf.render",
    details: dict | None = None,
) -> GalManagerError:
    return GalManagerError(
        ERR_ANNUAL_PDF_RENDER,
        message,
        stage=stage,
        details=details or {},
    )


def _write_error(
    message: str,
    *,
    stage: str = "annual_pdf.output",
    details: dict | None = None,
) -> GalManagerError:
    return GalManagerError(
        ERR_ANNUAL_PDF_WRITE,
        message,
        stage=stage,
        details=details or {},
    )


def _as_int(value, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_text(value, default: str = "") -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return default


def _list_of_dicts(value) -> list[dict]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, dict)]


def _safe_year(value) -> int:
    year = _as_int(value, 0)
    if 1970 <= year <= 9998:
        return year
    try:
        return int(time.localtime().tm_year)
    except (OverflowError, OSError, ValueError):
        return 2026


def _normalize_timestamp(value) -> int:
    if isinstance(value, bool) or value is None:
        return int(time.time())
    if isinstance(value, (int, float)):
        if math.isfinite(float(value)) and value > 0:
            try:
                time.localtime(int(value))
                return int(value)
            except (OverflowError, OSError, ValueError):
                pass
        return int(time.time())
    if isinstance(value, datetime):
        try:
            ts = int(value.timestamp())
            if ts > 0:
                return ts
        except (OverflowError, OSError, ValueError):
            pass
        return int(time.time())
    return int(time.time())


def _format_date(ts) -> str:
    value = _as_int(ts, 0)
    if value <= 0:
        return "—"
    try:
        return time.strftime("%Y-%m-%d", time.localtime(value))
    except (OverflowError, OSError, ValueError):
        return "—"


def _format_datetime(ts) -> str:
    value = _as_int(ts, 0)
    if value <= 0:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))
    except (OverflowError, OSError, ValueError):
        return "—"


def _compact_duration(seconds) -> str:
    total = max(0, _as_int(seconds, 0))
    if total < 60:
        return f"{total} 秒"
    if total < 3600:
        return f"{total // 60} 分钟"
    hours = total / 3600.0
    if hours >= 100:
        return f"{hours:.0f} 小时"
    return f"{hours:.1f} 小时"


def _detail_duration(seconds) -> str:
    total = max(0, _as_int(seconds, 0))
    if total < 60:
        return f"{total} 秒"
    hours, remainder = divmod(total, 3600)
    minutes = remainder // 60
    if hours <= 0:
        return f"{minutes} 分钟"
    if minutes:
        return f"{hours} 小时 {minutes} 分"
    return f"{hours} 小时"


def _lighten(rgb, amount: float):
    amount = max(0.0, min(1.0, float(amount)))
    return tuple(1.0 - (1.0 - channel) * amount for channel in rgb)


def _mix(rgb_a, rgb_b, amount: float):
    amount = max(0.0, min(1.0, float(amount)))
    return tuple(
        rgb_a[index] + (rgb_b[index] - rgb_a[index]) * amount
        for index in range(3)
    )


def _set_color(cr, rgb, alpha: float = 1.0) -> None:
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)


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


def _draw_card(
    cr,
    x: float,
    y: float,
    width: float,
    height: float,
    fill_rgb,
    *,
    radius: float = 10.0,
    fill_alpha: float = 1.0,
    stroke_rgb=None,
    stroke_alpha: float = 0.45,
    stroke_width: float = 0.7,
) -> None:
    cr.save()
    _rounded_rect(cr, x, y, width, height, radius)
    _set_color(cr, fill_rgb, fill_alpha)
    cr.fill_preserve()
    if stroke_rgb is not None:
        _set_color(cr, stroke_rgb, stroke_alpha)
        cr.set_line_width(stroke_width)
        cr.stroke()
    else:
        cr.new_path()
    cr.restore()


def _markup_line(text: str) -> str:
    escaped = _xml_escape(str(text or ""))
    return _BOLD_RE.sub(r"<b>\1</b>", escaped)


# ---------------------------------------------------------------------------
# Input normalisation and validation
# ---------------------------------------------------------------------------


def _validate_target_path(target_path) -> Path:
    if target_path is None:
        raise _write_error(
            "PDF 输出路径不能为空",
            stage="annual_pdf.validate_path",
        )
    try:
        raw = os.fspath(target_path)
    except TypeError as exc:
        raise _write_error(
            "PDF 输出路径无效：不支持的路径类型",
            stage="annual_pdf.validate_path",
            details={"path_type": type(target_path).__name__},
        ) from exc
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _write_error(
                "PDF 输出路径无效：路径编码无法识别",
                stage="annual_pdf.validate_path",
            ) from exc
    if not isinstance(raw, str):
        raise _write_error(
            "PDF 输出路径无效：不支持的路径类型",
            stage="annual_pdf.validate_path",
        )
    text = raw.strip()
    if not text:
        raise _write_error(
            "PDF 输出路径不能为空",
            stage="annual_pdf.validate_path",
        )
    if "\x00" in text:
        raise _write_error(
            "PDF 输出路径无效：包含非法字符",
            stage="annual_pdf.validate_path",
        )
    try:
        target = Path(text).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise _write_error(
            f"PDF 输出路径无效：{exc}",
            stage="annual_pdf.validate_path",
        ) from exc
    try:
        if target.exists() and target.is_dir():
            raise _write_error(
                f"PDF 输出路径是一个目录：{target}",
                stage="annual_pdf.validate_path",
                details={"path": str(target)},
            )
    except OSError:
        pass
    parent = target.parent
    try:
        if parent.exists():
            if not parent.is_dir():
                raise _write_error(
                    f"PDF 输出路径无效：上级路径不是目录（{parent}）",
                    stage="annual_pdf.validate_path",
                    details={"path": str(target)},
                )
            try:
                mode = parent.stat().st_mode
                if (mode & 0o222) == 0 or not os.access(parent, os.W_OK):
                    raise _write_error(
                        f"PDF 输出路径不可写：目录没有写入权限（{parent}）",
                        stage="annual_pdf.output",
                        details={"path": str(target)},
                    )
            except OSError:
                pass
        else:
            parent.mkdir(parents=True, exist_ok=True)
            if not parent.is_dir():
                raise _write_error(
                    f"PDF 输出路径无效：无法创建输出目录（{parent}）",
                    stage="annual_pdf.validate_path",
                    details={"path": str(target)},
                )
    except GalManagerError:
        raise
    except OSError as exc:
        raise _write_error(
            f"PDF 输出路径无效或无法创建目录：{exc}",
            stage="annual_pdf.validate_path",
            details={"path": str(target)},
        ) from exc
    return target


def _normalize_ai_summary(ai_summary, report: dict) -> tuple[str, str, int]:
    source = ai_summary
    if source is None and isinstance(report, dict):
        source = report.get("ai_summary")
    if isinstance(source, str):
        return source.strip(), "", 0
    if isinstance(source, dict):
        text = source.get("text")
        if not isinstance(text, str):
            text = ""
        model = _as_text(source.get("model"))
        ts = max(0, _as_int(source.get("ts"), 0))
        return text.strip(), model, ts
    return "", "", 0


def _load_cover_surface(path_value) -> cairo.ImageSurface | None:
    """Decode a cover thumbnail without touching GTK/display APIs.

    Any failure (missing file, corrupt image, missing GdkPixbuf) degrades to
    ``None`` so callers can fall back to a pastel placeholder.
    """
    if not isinstance(path_value, str):
        return None
    raw = path_value.strip()
    if not raw:
        return None
    try:
        path = Path(raw).expanduser()
        if not path.is_file():
            return None
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf  # noqa: WPS433 (lazy optional)

        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(path), 144, 216, True
        )
        if pixbuf is None:
            return None
        result = pixbuf.save_to_bufferv("png", [], [])
        if isinstance(result, (tuple, list)):
            if len(result) < 2 or not result[0]:
                return None
            buffer = result[1]
        else:
            buffer = result
        if not buffer:
            return None
        return cairo.ImageSurface.create_from_png(io.BytesIO(bytes(buffer)))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Document renderer
# ---------------------------------------------------------------------------


class _PDFDocument:
    def __init__(
        self,
        cr: cairo.Context,
        report: dict,
        *,
        ai_text: str = "",
        ai_model: str = "",
        ai_ts: int = 0,
        generated_ts: int = 0,
        include_covers: bool = True,
    ) -> None:
        self.cr = cr
        self.report = report if isinstance(report, dict) else {}
        self.ai_text = str(ai_text or "").strip()
        self.ai_model = str(ai_model or "").strip()
        self.ai_ts = max(0, _as_int(ai_ts, 0))
        self.generated_ts = max(0, _as_int(generated_ts, 0))
        self.include_covers = bool(include_covers)
        self.font_family = self._resolve_font_family()
        self.page_no = 0
        self.y = MARGIN_TOP
        self.year = _safe_year(self.report.get("year"))
        self._prepare_data()

    # -- font / layout helpers ---------------------------------------------

    @staticmethod
    def _resolve_font_family() -> str:
        family = ""
        try:
            font_map = PangoCairo.FontMap.get_default()
            available = {f.get_name() for f in font_map.list_families()}
            for candidate in FONT_CANDIDATES:
                if candidate in available:
                    family = candidate
                    break
        except Exception:
            family = ""
        if not family:
            family = "sans-serif"
        chain = [family] + [
            candidate
            for candidate in FONT_CANDIDATES
            if candidate != family
        ]
        chain.append("sans-serif")
        return ", ".join(chain)

    def _font_description(self, size: float, bold: bool = False):
        desc = Pango.FontDescription()
        desc.set_family(self.font_family)
        desc.set_absolute_size(max(1.0, float(size)) * Pango.SCALE)
        if bold:
            desc.set_weight(Pango.Weight.BOLD)
        return desc

    def _make_layout(
        self,
        text: str,
        width: float | None = None,
        size: float = 9.5,
        *,
        bold: bool = False,
        align=None,
        markup: bool = False,
        spacing: float = 0.0,
    ):
        layout = PangoCairo.create_layout(self.cr)
        layout.set_font_description(self._font_description(size, bold))
        if width is not None and width > 0:
            layout.set_width(int(max(1.0, width) * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        if align is not None:
            layout.set_alignment(align)
        if spacing > 0:
            layout.set_spacing(int(spacing * Pango.SCALE))
        value = str(text or "")
        if markup:
            try:
                layout.set_markup(value, -1)
            except Exception:
                layout.set_text(re.sub(r"<[^>]+>", "", value), -1)
        else:
            layout.set_text(value, -1)
        return layout

    @staticmethod
    def _layout_size(layout) -> tuple[float, float]:
        width, height = layout.get_size()
        return width / Pango.SCALE, height / Pango.SCALE

    def _fit_single_line(
        self, text: str, width: float, size: float, *, bold: bool = False
    ) -> str:
        value = str(text or "")
        if not value or width <= 0:
            return ""
        layout = self._make_layout(value, None, size, bold=bold)
        text_width, _ = self._layout_size(layout)
        if text_width <= width:
            return value
        low, high = 0, len(value)
        while low < high:
            middle = (low + high + 1) // 2
            probe = self._make_layout(
                value[:middle].rstrip() + "…", None, size, bold=bold
            )
            probe_width, _ = self._layout_size(probe)
            if probe_width <= width:
                low = middle
            else:
                high = middle - 1
        if low <= 0:
            return "…"
        return value[:low].rstrip() + "…"

    def _show_layout(
        self,
        layout,
        x: float,
        y: float,
        color=INK,
        alpha: float = 1.0,
    ) -> None:
        cr = self.cr
        cr.save()
        _set_color(cr, color, alpha)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        cr.restore()

    def _line_metrics(self, layout) -> list[tuple[float, float]]:
        count = layout.get_line_count()
        if count <= 0:
            return []
        metrics: list[tuple[float, float]] = []
        try:
            iterator = layout.get_iter()
            for index in range(count):
                _ink, logical = iterator.get_line_extents()
                metrics.append(
                    (
                        logical.y / Pango.SCALE,
                        max(1.0, logical.height / Pango.SCALE),
                    )
                )
                if index + 1 < count and not iterator.next_line():
                    break
        except Exception:
            # Extremely defensive fallback: treat the layout as one block.
            _, height = self._layout_size(layout)
            return [(0.0, max(1.0, height))]
        return metrics

    def _draw_layout_slice(
        self,
        layout,
        x: float,
        y: float,
        width: float,
        metrics: list[tuple[float, float]],
        start: int,
        end: int,
        color=INK,
    ) -> float:
        if start >= end or not metrics:
            return 0.0
        top = metrics[start][0]
        bottom = metrics[end - 1][0] + metrics[end - 1][1]
        height = max(1.0, bottom - top)
        cr = self.cr
        cr.save()
        cr.rectangle(x, y, max(1.0, width), height + 0.5)
        cr.clip()
        _set_color(cr, color, 1.0)
        cr.translate(x, y - top)
        PangoCairo.show_layout(cr, layout)
        cr.restore()
        return height

    # -- report data --------------------------------------------------------

    def _prepare_data(self) -> None:
        report = self.report
        overview = report.get("overview")
        self.overview = overview if isinstance(overview, dict) else {}
        self.total_seconds = max(0, _as_int(self.overview.get("total_seconds")))
        self.session_count = max(0, _as_int(self.overview.get("session_count")))
        self.games_played = max(0, _as_int(self.overview.get("games_played")))
        self.active_days = max(0, _as_int(self.overview.get("active_days")))
        self.completed_games = max(
            0, _as_int(self.overview.get("completed_games"))
        )
        self.added_games = max(0, _as_int(self.overview.get("added_games")))
        self.favorite_games = max(
            0, _as_int(self.overview.get("favorite_games"))
        )

        self.monthly = self._normalize_monthly(report.get("monthly"))
        daily = report.get("daily")
        self.daily = daily if isinstance(daily, dict) else {}

        raw_weekday = report.get("weekday_seconds")
        weekday_values = (
            list(raw_weekday) if isinstance(raw_weekday, (list, tuple)) else []
        )
        self.weekday_seconds = [
            max(0, _as_int(weekday_values[i])) if i < len(weekday_values) else 0
            for i in range(7)
        ]
        raw_names = report.get("weekday_names")
        names = list(raw_names) if isinstance(raw_names, (list, tuple)) else []
        self.weekday_names = [
            _as_text(names[i]) if i < len(names) and _as_text(names[i]) else WEEKDAY_NAMES[i]
            for i in range(7)
        ]

        raw_period = report.get("period_seconds")
        period = raw_period if isinstance(raw_period, dict) else {}
        self.period_seconds = {
            name: max(0, _as_int(period.get(name))) for name in PERIOD_NAMES
        }

        self.top_weekday = _as_text(report.get("top_weekday")) or "—"
        self.top_period = _as_text(report.get("top_period")) or "—"
        top_month = _as_int(report.get("top_month"), 0)
        if not (1 <= top_month <= 12):
            if any(item["seconds"] > 0 for item in self.monthly):
                top_month = (
                    max(
                        range(12),
                        key=lambda index: (
                            self.monthly[index]["seconds"],
                            self.monthly[index]["sessions"],
                        ),
                    )
                    + 1
                )
            else:
                top_month = 0
        self.top_month = top_month

        self.top_games = _list_of_dicts(report.get("top_games"))
        self.completed_list = _list_of_dicts(report.get("completed_list"))
        bests = report.get("bests")
        self.bests = bests if isinstance(bests, dict) else {}
        self.brands = _list_of_dicts(report.get("brands"))
        self.tags = _list_of_dicts(report.get("tags"))
        self.duration_distribution = _list_of_dicts(
            report.get("duration_distribution")
        )

    def _normalize_monthly(self, raw) -> list[dict]:
        by_month: dict[int, dict] = {}
        raw_list = list(raw) if isinstance(raw, (list, tuple)) else []
        for index, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            month = _as_int(item.get("month"), index + 1)
            if 1 <= month <= 12:
                by_month[month] = {
                    "month": month,
                    "seconds": max(0, _as_int(item.get("seconds"))),
                    "sessions": max(0, _as_int(item.get("sessions"))),
                }
        return [
            by_month.get(
                month,
                {"month": month, "seconds": 0, "sessions": 0},
            )
            for month in range(1, 13)
        ]

    # -- page management ----------------------------------------------------

    def _start_page(self) -> None:
        if self.page_no > 0:
            self.cr.show_page()
        self.page_no += 1
        self.y = MARGIN_TOP
        self._draw_page_chrome()

    def _draw_page_chrome(self) -> None:
        cr = self.cr
        cr.save()
        cr.rectangle(0, 0, PAGE_WIDTH, PAGE_HEIGHT)
        cr.clip()
        _set_color(cr, PAGE_BG)
        cr.paint()
        # Soft pastel corner accents keep pages warm without hurting contrast.
        _set_color(cr, PINK, 0.10)
        cr.arc(PAGE_WIDTH - 20.0, 10.0, 86.0, 0.0, 2.0 * math.pi)
        cr.fill()
        _set_color(cr, LAVENDER, 0.08)
        cr.arc(18.0, PAGE_HEIGHT - 16.0, 74.0, 0.0, 2.0 * math.pi)
        cr.fill()
        cr.restore()

        footer_y = CONTENT_BOTTOM + 10.0
        cr.save()
        _set_color(cr, _lighten(MUTED, 0.55), 0.8)
        cr.set_line_width(0.6)
        cr.move_to(MARGIN_X, footer_y)
        cr.line_to(PAGE_WIDTH - MARGIN_X, footer_y)
        cr.stroke()
        cr.restore()

        left = self._make_layout(
            f"GalManager · {self.year} 年度报告", None, 7.5
        )
        self._show_layout(left, MARGIN_X, footer_y + 6.0, MUTED, 0.9)
        right = self._make_layout(f"第 {self.page_no} 页", None, 7.5)
        right_width, _ = self._layout_size(right)
        self._show_layout(
            right,
            PAGE_WIDTH - MARGIN_X - right_width,
            footer_y + 6.0,
            MUTED,
            0.9,
        )

    def _ensure_space(self, height: float) -> bool:
        if self.y + height > CONTENT_BOTTOM:
            self._start_page()
            return True
        return False

    # -- shared blocks ------------------------------------------------------

    def _section_header(
        self,
        title: str,
        subtitle: str = "",
        *,
        accent=PINK,
        keep_with: float = 36.0,
    ) -> None:
        height = 28.0 if not subtitle else 42.0
        self._ensure_space(height + keep_with)
        cr = self.cr
        _draw_card(cr, MARGIN_X, self.y + 4.0, 5.0, 17.0, accent, radius=2.5)
        title_layout = self._make_layout(
            self._fit_single_line(title, CONTENT_WIDTH - 22.0, 14.0, bold=True),
            None,
            14.0,
            bold=True,
        )
        self._show_layout(title_layout, MARGIN_X + 13.0, self.y, INK)
        if subtitle:
            sub = self._fit_single_line(
                subtitle, CONTENT_WIDTH - 22.0, 8.6
            )
            sub_layout = self._make_layout(sub, None, 8.6)
            self._show_layout(
                sub_layout, MARGIN_X + 13.0, self.y + 20.5, MUTED
            )
        self.y += height

    def _draw_subheading(
        self,
        title: str,
        note: str = "",
        *,
        accent=PINK,
        keep_with: float = 26.0,
    ) -> None:
        self._ensure_space(24.0 + keep_with)
        cr = self.cr
        _draw_card(cr, MARGIN_X + 2.0, self.y + 4.0, 4.0, 12.0, accent, radius=2.0)
        title_layout = self._make_layout(
            self._fit_single_line(title, CONTENT_WIDTH * 0.45, 10.2, bold=True),
            None,
            10.2,
            bold=True,
        )
        _, title_h = self._layout_size(title_layout)
        self._show_layout(title_layout, MARGIN_X + 11.0, self.y + 1.0, INK)
        if note:
            title_w, _ = self._layout_size(title_layout)
            note_text = self._fit_single_line(
                note, max(40.0, CONTENT_WIDTH - title_w - 30.0), 8.0
            )
            note_layout = self._make_layout(note_text, None, 8.0)
            _, note_h = self._layout_size(note_layout)
            self._show_layout(
                note_layout,
                MARGIN_X + 19.0 + title_w,
                self.y + 1.0 + (title_h - note_h),
                MUTED,
            )
        self.y += 22.0

    def _empty_note(self, text: str) -> None:
        layout = self._make_layout(
            text, CONTENT_WIDTH - 26.0, 9.2, spacing=2.0
        )
        _, text_h = self._layout_size(layout)
        card_h = max(40.0, text_h + 20.0)
        self._ensure_space(card_h + 10.0)
        _draw_card(
            self.cr,
            MARGIN_X,
            self.y,
            CONTENT_WIDTH,
            card_h,
            _lighten(LAVENDER, 0.16),
            radius=9.0,
            stroke_rgb=_lighten(LAVENDER, 0.45),
        )
        self._show_layout(layout, MARGIN_X + 13.0, self.y + 10.0, MUTED)
        self.y += card_h + 12.0

    # -- page 1 -------------------------------------------------------------

    def render(self) -> None:
        self._start_page()
        self._draw_hero()
        self._draw_overview()
        self._draw_monthly_chart()
        self._draw_rhythm_strip()
        # Always start a fresh page so the report is genuinely multi-page and
        # page 1 stays a clean cover/overview sheet.
        self._start_page()
        self._draw_activity()
        self._draw_top_games()
        self._draw_taste_section()
        self._draw_bests()
        self._draw_completed()
        self._draw_ai_section()

    def _draw_hero(self) -> None:
        cr = self.cr
        x, y = MARGIN_X, self.y
        width, height = CONTENT_WIDTH, 122.0
        cr.save()
        _rounded_rect(cr, x, y, width, height, 14.0)
        gradient = cairo.LinearGradient(x, y, x + width, y + height)
        gradient.add_color_stop_rgb(0.0, *_lighten(PINK, 0.36))
        gradient.add_color_stop_rgb(0.55, *_lighten(LAVENDER, 0.34))
        gradient.add_color_stop_rgb(1.0, *_lighten(MINT, 0.34))
        cr.set_source(gradient)
        cr.fill_preserve()
        cr.clip()
        for cx, cy, radius, color in (
            (x + width - 46.0, y + 20.0, 62.0, PINK),
            (x + width - 112.0, y + height - 4.0, 44.0, LAVENDER),
            (x + width - 174.0, y + 8.0, 28.0, MINT),
        ):
            _set_color(cr, color, 0.16)
            cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
            cr.fill()
        cr.restore()

        label = self._make_layout("GALMANAGER · 年度报告", None, 8.6, bold=True)
        self._show_layout(label, x + 20.0, y + 15.0, ROSE, 0.95)
        title = self._make_layout(f"{self.year} 年度报告", None, 27.0, bold=True)
        self._show_layout(title, x + 20.0, y + 31.0, INK)
        date_text = _format_date(self.generated_ts)
        subtitle = (
            f"生成日期：{date_text} · 全年游玩 {_detail_duration(self.total_seconds)}"
            f" · {self.session_count} 次会话"
        )
        subtitle_layout = self._make_layout(
            self._fit_single_line(subtitle, width - 40.0, 9.4), None, 9.4
        )
        self._show_layout(subtitle_layout, x + 20.0, y + 78.0, INK, 0.85)
        tagline = self._make_layout(
            self._fit_single_line(
                "记录这一年与 Galgame 相遇的每一段时光",
                width - 40.0,
                8.4,
            ),
            None,
            8.4,
        )
        self._show_layout(tagline, x + 20.0, y + 96.0, MUTED, 0.9)
        self.y = y + height + 16.0

    def _draw_overview(self) -> None:
        self._section_header("年度总览", "全年游玩数据一览", accent=PINK, keep_with=144.0)
        metrics = (
            ("年度总时长", _compact_duration(self.total_seconds), PINK),
            ("游玩次数", f"{self.session_count} 次", ROSE),
            ("游玩游戏", f"{self.games_played} 款", LAVENDER),
            ("活跃天数", f"{self.active_days} 天", MINT),
            ("通关游戏", f"{self.completed_games} 款", PEACH),
            ("新增游戏", f"{self.added_games} 款", LAVENDER_DARK),
            ("收藏游戏", f"{self.favorite_games} 款", ROSE),
        )
        gap = 10.0
        columns = 4
        card_w = (CONTENT_WIDTH - gap * (columns - 1)) / columns
        card_h = 62.0
        for index, (label_text, value_text, color) in enumerate(metrics):
            row, column = divmod(index, columns)
            card_x = MARGIN_X + column * (card_w + gap)
            card_y = self.y + row * (card_h + gap)
            _draw_card(
                self.cr,
                card_x,
                card_y,
                card_w,
                card_h,
                _lighten(color, 0.16),
                radius=10.0,
                stroke_rgb=_lighten(color, 0.5),
            )
            value_str = self._fit_single_line(
                value_text, card_w - 18.0, 12.6, bold=True
            )
            value_layout = self._make_layout(value_str, None, 12.6, bold=True)
            self._show_layout(
                value_layout, card_x + 10.0, card_y + 12.0, INK
            )
            label_layout = self._make_layout(
                self._fit_single_line(label_text, card_w - 18.0, 8.4),
                None,
                8.4,
            )
            self._show_layout(
                label_layout, card_x + 10.0, card_y + 38.0, MUTED
            )
        rows = math.ceil(len(metrics) / columns)
        self.y += rows * card_h + (rows - 1) * gap + 14.0

    def _draw_monthly_chart(self) -> None:
        top_month = self.top_month
        subtitle = (
            f"最活跃月份：{top_month} 月"
            if 1 <= top_month <= 12
            else "本年度暂无月度游玩数据"
        )
        self._section_header("月度趋势", subtitle, accent=LAVENDER, keep_with=190.0)
        cr = self.cr
        card_x, card_y = MARGIN_X, self.y
        card_w, card_h = CONTENT_WIDTH, 186.0
        _draw_card(
            cr,
            card_x,
            card_y,
            card_w,
            card_h,
            _lighten(PINK, 0.07),
            radius=12.0,
            stroke_rgb=_lighten(PINK, 0.42),
        )
        plot_left = card_x + 18.0
        plot_right = card_x + card_w - 18.0
        plot_top = card_y + 34.0
        plot_bottom = card_y + card_h - 30.0
        plot_w = plot_right - plot_left
        plot_h = plot_bottom - plot_top
        slot_w = plot_w / 12.0
        bar_w = min(20.0, slot_w * 0.54)
        max_seconds = max(
            [item["seconds"] for item in self.monthly] or [0]
        )
        # Baseline.
        cr.save()
        _set_color(cr, _lighten(MUTED, 0.55), 0.85)
        cr.set_line_width(0.7)
        cr.move_to(plot_left, plot_bottom)
        cr.line_to(plot_right, plot_bottom)
        cr.stroke()
        cr.restore()
        for index, item in enumerate(self.monthly):
            seconds = item["seconds"]
            slot_center = plot_left + slot_w * index + slot_w / 2.0
            bar_h = 0.0
            if max_seconds > 0 and seconds > 0:
                bar_h = max(2.0, (seconds / max_seconds) * plot_h)
            bar_x = slot_center - bar_w / 2.0
            bar_y = plot_bottom - bar_h
            if bar_h > 0:
                is_top = 1 <= top_month <= 12 and item["month"] == top_month
                fill = ROSE if is_top else _lighten(PINK, 0.55)
                _draw_card(
                    cr,
                    bar_x,
                    bar_y,
                    bar_w,
                    bar_h,
                    fill,
                    radius=min(3.5, bar_w / 2.0),
                )
                if seconds > 0:
                    value_text = _compact_duration(seconds)
                    value_layout = self._make_layout(value_text, None, 6.8)
                    value_w, _ = self._layout_size(value_layout)
                    if value_w > slot_w - 2.0:
                        value_text = self._fit_single_line(
                            value_text, slot_w - 2.0, 6.8
                        )
                        value_layout = self._make_layout(value_text, None, 6.8)
                        value_w, _ = self._layout_size(value_layout)
                    value_y = max(plot_top - 12.0, bar_y - 10.5)
                    self._show_layout(
                        value_layout,
                        slot_center - value_w / 2.0,
                        value_y,
                        MUTED,
                        0.95,
                    )
            month_label = self._make_layout(
                f"{item['month']}月", slot_w, 7.6, align=Pango.Alignment.CENTER
            )
            self._show_layout(
                month_label, plot_left + slot_w * index, plot_bottom + 7.0, MUTED
            )
        self.y = card_y + card_h + 14.0

    def _draw_rhythm_strip(self) -> None:
        items = (
            ("最活跃月份", f"{self.top_month} 月" if 1 <= self.top_month <= 12 else "—", PINK),
            ("最活跃星期", self.top_weekday, LAVENDER),
            ("最活跃时段", self.top_period, MINT),
        )
        gap = 10.0
        tile_w = (CONTENT_WIDTH - gap * 2.0) / 3.0
        tile_h = 52.0
        self._ensure_space(tile_h)
        for index, (label_text, value_text, color) in enumerate(items):
            x = MARGIN_X + index * (tile_w + gap)
            _draw_card(
                self.cr,
                x,
                self.y,
                tile_w,
                tile_h,
                _lighten(color, 0.16),
                radius=10.0,
                stroke_rgb=_lighten(color, 0.48),
            )
            label_layout = self._make_layout(label_text, None, 8.2)
            self._show_layout(label_layout, x + 12.0, self.y + 9.0, MUTED)
            value_layout = self._make_layout(
                self._fit_single_line(value_text, tile_w - 24.0, 12.0, bold=True),
                None,
                12.0,
                bold=True,
            )
            self._show_layout(
                value_layout, x + 12.0, self.y + 26.0, INK
            )
        self.y += tile_h + 10.0

    # -- activity page ------------------------------------------------------

    def _draw_activity(self) -> None:
        subtitle = (
            f"最活跃月份：{self.top_month} 月 · 最活跃星期：{self.top_weekday}"
            f" · 最活跃时段：{self.top_period}"
            if 1 <= self.top_month <= 12
            else f"最活跃星期：{self.top_weekday} · 最活跃时段：{self.top_period}"
        )
        self._section_header(
            "活跃足迹", subtitle, accent=MINT, keep_with=140.0
        )
        self._draw_heatmap()
        self._draw_weekday_period()
        self.y += 4.0

    def _draw_heatmap(self) -> None:
        card_h = 128.0
        self._ensure_space(card_h + 10.0)
        cr = self.cr
        x, y, width = MARGIN_X, self.y, CONTENT_WIDTH
        _draw_card(
            cr,
            x,
            y,
            width,
            card_h,
            _lighten(MINT, 0.12),
            radius=12.0,
            stroke_rgb=_lighten(MINT, 0.45),
        )
        title_layout = self._make_layout("年度日历热力图", None, 10.2, bold=True)
        self._show_layout(title_layout, x + 16.0, y + 11.0, INK)
        # Legend (right aligned).
        legend_y = y + 13.5
        high_layout = self._make_layout("多", None, 7.0)
        high_w, high_h = self._layout_size(high_layout)
        high_x = x + width - 16.0 - high_w
        self._show_layout(
            high_layout, high_x, legend_y + (8.0 - high_h) / 2.0, MUTED
        )
        low_layout = self._make_layout("少", None, 7.0)
        low_w, low_h = self._layout_size(low_layout)
        legend_sq = 7.0
        legend_gap = 1.6
        swatch_total = 5 * legend_sq + 4 * legend_gap
        low_x = high_x - swatch_total - 10.0 - low_w
        self._show_layout(
            low_layout, low_x, legend_y + (8.0 - low_h) / 2.0, MUTED
        )
        swatch_x = low_x + low_w + 5.0
        swatch_colors = (
            (0.955, 0.935, 0.955),
            _mix((1.0, 0.86, 0.90), ROSE, 0.25),
            _mix((1.0, 0.86, 0.90), ROSE, 0.5),
            _mix((1.0, 0.86, 0.90), ROSE, 0.75),
            ROSE,
        )
        for index, color in enumerate(swatch_colors):
            _draw_card(
                cr,
                swatch_x + index * (legend_sq + legend_gap),
                legend_y,
                legend_sq,
                legend_sq,
                color,
                radius=1.8,
            )

        first_day = date(self.year, 1, 1)
        next_year = date(self.year + 1, 1, 1)
        day_count = (next_year - first_day).days
        offset = first_day.weekday()
        step = 9.0
        cell = 7.6
        grid_x = x + 16.0
        grid_top = y + 48.0

        # Month labels along the top of the grid.
        last_label_col = -2
        for month in range(1, 13):
            month_start = date(self.year, month, 1)
            day_index = (month_start - first_day).days
            column = (offset + day_index) // 7
            if column == last_label_col or column > 52:
                continue
            last_label_col = column
            month_layout = self._make_layout(f"{month}月", None, 6.4)
            self._show_layout(
                month_layout,
                grid_x + column * step,
                y + 32.0,
                MUTED,
                0.95,
            )

        day_totals: list[int] = []
        for day_index in range(day_count):
            current = first_day + timedelta(days=day_index)
            seconds = _as_int(self.daily.get(current.isoformat()), 0)
            day_totals.append(max(0, seconds))
        max_day = max(day_totals) if day_totals else 0
        for day_index, seconds in enumerate(day_totals):
            column = (offset + day_index) // 7
            row = (offset + day_index) % 7
            if column > 52:
                continue
            cell_x = grid_x + column * step
            cell_y = grid_top + row * step
            if max_day <= 0 or seconds <= 0:
                color = (0.955, 0.935, 0.955)
            else:
                ratio = math.log1p(seconds) / math.log1p(max_day)
                ratio = max(0.18, min(1.0, ratio))
                color = _mix((1.0, 0.86, 0.90), ROSE, ratio)
            _draw_card(
                cr,
                cell_x,
                cell_y,
                cell,
                cell,
                color,
                radius=1.6,
                stroke_rgb=_lighten(ROSE, 0.75) if seconds <= 0 else None,
                stroke_alpha=0.5,
                stroke_width=0.4,
            )
        self.y += card_h + 12.0

    def _draw_weekday_period(self) -> None:
        card_h = 166.0
        self._ensure_space(card_h + 10.0)
        cr = self.cr
        x, y, width = MARGIN_X, self.y, CONTENT_WIDTH
        _draw_card(
            cr,
            x,
            y,
            width,
            card_h,
            _lighten(LAVENDER, 0.12),
            radius=12.0,
            stroke_rgb=_lighten(LAVENDER, 0.45),
        )
        gap = 18.0
        col_w = (width - 32.0 - gap) / 2.0
        left_x = x + 16.0
        right_x = left_x + col_w + gap
        for col_x, title_text, color in (
            (left_x, "星期分布", LAVENDER_DARK),
            (right_x, "时段分布", MINT_DARK),
        ):
            title_layout = self._make_layout(title_text, None, 9.6, bold=True)
            self._show_layout(title_layout, col_x, y + 12.0, INK)

        self._draw_mini_bars(
            left_x,
            y + 34.0,
            col_w,
            list(self.weekday_names),
            self.weekday_seconds,
            LAVENDER_DARK,
            ROSE,
            row_h=17.0,
        )
        period_values = [self.period_seconds[name] for name in PERIOD_NAMES]
        self._draw_mini_bars(
            right_x,
            y + 34.0,
            col_w,
            list(PERIOD_NAMES),
            period_values,
            MINT_DARK,
            PEACH_DARK,
            row_h=17.0,
        )
        self.y += card_h + 12.0

    def _draw_mini_bars(
        self,
        col_x: float,
        top: float,
        col_w: float,
        labels: list[str],
        values: list[int],
        color,
        highlight,
        *,
        row_h: float = 17.0,
    ) -> None:
        cr = self.cr
        max_value = max(values) if values else 0
        top_index = -1
        if max_value > 0:
            top_index = max(range(len(values)), key=lambda i: values[i])
        label_w = 42.0
        value_w = 62.0
        track_x = col_x + label_w + 4.0
        track_w = max(12.0, col_w - label_w - value_w - 10.0)
        bar_h = 7.0
        for index, name in enumerate(labels):
            value = values[index] if index < len(values) else 0
            row_y = top + index * row_h
            label_layout = self._make_layout(
                self._fit_single_line(str(name), label_w, 8.2), None, 8.2
            )
            _, label_h = self._layout_size(label_layout)
            self._show_layout(
                label_layout, col_x, row_y + (row_h - label_h) / 2.0, MUTED
            )
            bar_y = row_y + (row_h - bar_h) / 2.0
            _draw_card(
                cr,
                track_x,
                bar_y,
                track_w,
                bar_h,
                (0.945, 0.93, 0.955),
                radius=3.5,
            )
            if max_value > 0 and value > 0:
                fill_w = max(2.0, track_w * (value / max_value))
                fill_color = highlight if index == top_index else color
                _draw_card(
                    cr,
                    track_x,
                    bar_y,
                    fill_w,
                    bar_h,
                    fill_color,
                    radius=3.5,
                )
            value_text = _compact_duration(value)
            value_layout = self._make_layout(
                self._fit_single_line(value_text, value_w, 7.6), None, 7.6
            )
            _, value_h = self._layout_size(value_layout)
            self._show_layout(
                value_layout,
                col_x + col_w - value_w,
                row_y + (row_h - value_h) / 2.0,
                MUTED,
            )

    # -- top games ----------------------------------------------------------

    def _draw_top_games(self) -> None:
        subtitle = (
            f"共 {self.games_played} 款游玩过的游戏，按年度时长排序"
            if self.top_games or self.games_played
            else "本年度还没有游玩记录"
        )
        self._section_header(
            "年度 Top 游戏", subtitle, accent=ROSE, keep_with=74.0
        )
        if not self.top_games:
            self._empty_note(
                "本年度暂无游玩记录，期待新的一年与更多故事相遇。"
            )
            return
        palette = (PINK, LAVENDER, MINT, PEACH)
        for index, item in enumerate(self.top_games[:20]):
            item_y = self.y
            title = _as_text(item.get("title")) or "未命名"
            if len(title) > 84:
                title = title[:83].rstrip() + "…"
            seconds = max(0, _as_int(item.get("seconds")))
            sessions = max(0, _as_int(item.get("sessions")))
            brand = _as_text(item.get("brand")) or "未知品牌"
            rating = _as_float(item.get("rating"))
            color = palette[index % len(palette)]
            rank_w = 20.0
            pad = 10.0
            cover_w = 36.0
            cover_h = 50.0
            text_x = MARGIN_X + pad + rank_w + 4.0 + cover_w + 10.0
            text_w = MARGIN_X + CONTENT_WIDTH - 12.0 - text_x
            title_layout = self._make_layout(title, text_w, 10.4, bold=True)
            _, title_h = self._layout_size(title_layout)
            meta_parts = [
                f"时长 {_detail_duration(seconds)}",
                f"{sessions} 次",
                f"品牌 {brand}",
            ]
            if rating is not None:
                meta_parts.append(f"评分 {rating:.1f}")
            meta_text = self._fit_single_line(
                " · ".join(meta_parts), text_w, 8.3
            )
            meta_layout = self._make_layout(meta_text, None, 8.3)
            _, meta_h = self._layout_size(meta_layout)
            content_h = title_h + 3.0 + meta_h
            row_h = max(cover_h, content_h) + 14.0
            if row_h > CONTENT_BOTTOM - MARGIN_TOP:
                row_h = CONTENT_BOTTOM - MARGIN_TOP
            self._ensure_space(row_h + 6.0)
            item_y = self.y
            _draw_card(
                self.cr,
                MARGIN_X,
                item_y,
                CONTENT_WIDTH,
                row_h,
                _lighten(color, 0.13),
                radius=10.0,
                stroke_rgb=_lighten(color, 0.46),
            )
            # Rank number.
            rank_layout = self._make_layout(
                str(index + 1), rank_w, 10.6, bold=True, align=Pango.Alignment.CENTER
            )
            self._show_layout(
                rank_layout,
                MARGIN_X + pad,
                item_y + (row_h - 14.0) / 2.0,
                _mix(color, INK, 0.35),
            )
            # Cover or placeholder.
            cover_x = MARGIN_X + pad + rank_w + 4.0
            cover_y = item_y + (row_h - cover_h) / 2.0
            self._draw_cover_box(
                cover_x,
                cover_y,
                cover_w,
                cover_h,
                item.get("cover_path"),
                title,
                color,
            )
            # Title and meta.
            text_block_h = content_h
            text_y = item_y + max(7.0, (row_h - text_block_h) / 2.0)
            self._show_layout(title_layout, text_x, text_y, INK)
            self._show_layout(
                meta_layout, text_x, text_y + title_h + 3.0, MUTED
            )
            self.y = item_y + row_h + 6.0
        self.y += 6.0

    def _draw_cover_box(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        cover_path,
        title: str,
        color,
    ) -> None:
        cr = self.cr
        surface = (
            _load_cover_surface(cover_path)
            if self.include_covers
            else None
        )
        if surface is not None:
            try:
                cr.save()
                _rounded_rect(cr, x, y, width, height, 6.0)
                cr.clip()
                src_w = max(1, surface.get_width())
                src_h = max(1, surface.get_height())
                scale = max(width / src_w, height / src_h)
                draw_w = src_w * scale
                draw_h = src_h * scale
                cr.translate(
                    x + (width - draw_w) / 2.0,
                    y + (height - draw_h) / 2.0,
                )
                cr.scale(scale, scale)
                cr.set_source_surface(surface, 0, 0)
                cr.paint()
                cr.restore()
                cr.save()
                _rounded_rect(cr, x, y, width, height, 6.0)
                _set_color(cr, _lighten(color, 0.4), 0.8)
                cr.set_line_width(0.6)
                cr.stroke()
                cr.restore()
                return
            except Exception:
                try:
                    cr.restore()
                except Exception:
                    pass
        _draw_card(
            cr,
            x,
            y,
            width,
            height,
            _lighten(color, 0.5),
            radius=6.0,
            stroke_rgb=_lighten(color, 0.35),
        )
        initial = (title.strip() or "?")[0]
        initial_layout = self._make_layout(
            initial, width, 15.0, bold=True, align=Pango.Alignment.CENTER
        )
        _, initial_h = self._layout_size(initial_layout)
        self._show_layout(
            initial_layout,
            x,
            y + (height - initial_h) / 2.0,
            (1.0, 1.0, 1.0),
            0.96,
        )

    # -- brands / tags / distribution --------------------------------------

    def _draw_taste_section(self) -> None:
        self._section_header(
            "品牌与口味",
            "品牌分布、标签热度与单次游玩时长分布",
            accent=LAVENDER_DARK,
            keep_with=52.0,
        )
        self._draw_taste_group(
            "品牌分布",
            "按年度游玩时长排序",
            self.brands,
            ROSE,
            "本年度暂无品牌分布数据（游戏可能缺少品牌元数据）。",
            lambda item: (
                _as_text(item.get("name")) or "未知品牌",
                max(0, _as_int(item.get("seconds"))),
                max(0, _as_int(item.get("games"))),
            ),
            "seconds",
        )
        self._draw_taste_group(
            "标签分布",
            "按关联游戏年度时长加权",
            self.tags,
            LAVENDER_DARK,
            "本年度暂无标签分布数据（游戏可能缺少标签元数据）。",
            lambda item: (
                _as_text(item.get("label")) or _as_text(item.get("name")) or "未知标签",
                max(0, _as_int(item.get("seconds"))),
                max(0, _as_int(item.get("games"))),
            ),
            "weight",
        )
        self._draw_taste_group(
            "单次游玩时长分布",
            "按本年度已结束游玩记录统计",
            self.duration_distribution,
            MINT_DARK,
            "本年度暂无单次游玩时长分布数据。",
            lambda item: (
                _as_text(item.get("label")) or "未知区间",
                max(0, _as_int(item.get("seconds"))),
                max(0, _as_int(item.get("count"))),
            ),
            "distribution",
        )
        self.y += 4.0

    def _draw_taste_group(
        self,
        title: str,
        note: str,
        items: list[dict],
        color,
        empty_text: str,
        extractor,
        mode: str,
    ) -> None:
        if not items:
            self._draw_subheading(title, note, accent=color, keep_with=72.0)
            self._empty_note(empty_text)
            return
        rows = []
        for item in items[:12]:
            label, primary, secondary = extractor(item)
            rows.append((label, primary, secondary))
        self._draw_subheading(title, note, accent=color, keep_with=26.0)
        if mode == "seconds":
            max_primary = max((row[1] for row in rows), default=0)
            value_formatter = lambda p, s: f"{_compact_duration(p)} · {s} 款"
        elif mode == "weight":
            max_primary = max((row[1] for row in rows), default=0)
            value_formatter = lambda p, s: f"{_compact_duration(p)} · {s} 款"
        else:
            max_primary = max((row[1] for row in rows), default=0)
            value_formatter = lambda p, s: f"{s} 次 · {_compact_duration(p)}"
        row_h = 20.0
        for label, primary, secondary in rows:
            self._ensure_space(row_h + 2.0)
            ratio = (
                max(0.0, min(1.0, primary / max_primary))
                if max_primary > 0
                else 0.0
            )
            self._draw_distribution_row(
                self.y,
                row_h,
                label,
                value_formatter(primary, secondary),
                ratio,
                color,
            )
            self.y += row_h
        self.y += 8.0

    def _draw_distribution_row(
        self,
        y: float,
        row_h: float,
        label: str,
        value_text: str,
        ratio: float,
        color,
    ) -> None:
        cr = self.cr
        x = MARGIN_X + 16.0
        available = CONTENT_WIDTH - 32.0
        label_w = 150.0
        value_w = 122.0
        label_text = self._fit_single_line(label, label_w, 9.0)
        label_layout = self._make_layout(label_text, None, 9.0)
        _, label_h = self._layout_size(label_layout)
        self._show_layout(
            label_layout, x, y + (row_h - label_h) / 2.0, INK
        )
        track_x = x + label_w + 8.0
        track_w = max(20.0, available - label_w - value_w - 16.0)
        bar_h = 8.0
        bar_y = y + (row_h - bar_h) / 2.0
        _draw_card(
            cr,
            track_x,
            bar_y,
            track_w,
            bar_h,
            (0.95, 0.935, 0.955),
            radius=4.0,
        )
        if ratio > 0:
            fill_w = max(3.0, track_w * max(0.0, min(1.0, ratio)))
            _draw_card(
                cr, track_x, bar_y, fill_w, bar_h, color, radius=4.0
            )
        value_txt = self._fit_single_line(value_text, value_w, 8.0)
        value_layout = self._make_layout(value_txt, None, 8.0)
        _, value_h = self._layout_size(value_layout)
        self._show_layout(
            value_layout,
            x + available - value_w,
            y + (row_h - value_h) / 2.0,
            MUTED,
        )

    # -- bests / completed --------------------------------------------------

    def _draw_bests(self) -> None:
        self._section_header(
            "年度之最", "这一年最值得记住的瞬间", accent=PEACH_DARK, keep_with=70.0
        )
        bests = self.bests

        def session_text(key):
            item = bests.get(key)
            if not isinstance(item, dict):
                return "暂无数据"
            title = _as_text(item.get("title")) or "未命名"
            seconds = max(0, _as_int(item.get("seconds")))
            date_text = _as_text(item.get("date"))
            parts = [title, _detail_duration(seconds)]
            if date_text:
                parts.append(date_text)
            return " · ".join(parts)

        def game_text(key, value_fn):
            item = bests.get(key)
            if not isinstance(item, dict):
                return "暂无数据"
            title = _as_text(item.get("title")) or "未命名"
            return f"{title} · {value_fn(item)}"

        entries = [
            ("最长单次游玩", session_text("longest_session"), PINK),
            (
                "年度时长最长",
                game_text(
                    "longest_game",
                    lambda item: _detail_duration(item.get("seconds")),
                ),
                LAVENDER,
            ),
            (
                "游玩次数最多",
                game_text(
                    "most_sessions_game",
                    lambda item: f"{max(0, _as_int(item.get('sessions')))} 次",
                ),
                MINT,
            ),
            (
                "评分最高游戏",
                game_text(
                    "highest_rated_game",
                    lambda item: (
                        f"{rating:.1f} 分"
                        if (rating := _as_float(item.get("rating"))) is not None
                        else "暂无评分"
                    ),
                ),
                PEACH,
            ),
            ("最早一次游玩", session_text("earliest_session"), LAVENDER),
            ("最晚一次游玩", session_text("latest_session"), PINK),
        ]
        gap = 10.0
        card_w = (CONTENT_WIDTH - gap) / 2.0
        for start in range(0, len(entries), 2):
            row_entries = entries[start : start + 2]
            prepared = []
            max_text_h = 12.0
            for label_text, value_text, color in row_entries:
                value_clipped = value_text
                if len(value_clipped) > 120:
                    value_clipped = value_clipped[:119].rstrip() + "…"
                layout = self._make_layout(value_clipped, card_w - 22.0, 8.8)
                _, text_h = self._layout_size(layout)
                max_text_h = max(max_text_h, text_h)
                prepared.append((label_text, layout, text_h, color))
            row_h = max(54.0, 9.0 + 12.0 + 4.0 + max_text_h + 10.0)
            self._ensure_space(row_h + 8.0)
            row_y = self.y
            for column, (label_text, layout, text_h, color) in enumerate(prepared):
                card_x = MARGIN_X + column * (card_w + gap)
                _draw_card(
                    self.cr,
                    card_x,
                    row_y,
                    card_w,
                    row_h,
                    _lighten(color, 0.14),
                    radius=10.0,
                    stroke_rgb=_lighten(color, 0.47),
                )
                label_layout = self._make_layout(
                    self._fit_single_line(label_text, card_w - 22.0, 8.4, bold=True),
                    None,
                    8.4,
                    bold=True,
                )
                self._show_layout(
                    label_layout,
                    card_x + 11.0,
                    row_y + 9.0,
                    _mix(color, INK, 0.35),
                )
                self._show_layout(
                    layout, card_x + 11.0, row_y + 25.0, INK
                )
            self.y = row_y + row_h + 8.0
        self.y += 4.0

    def _draw_completed(self) -> None:
        subtitle = (
            f"本年度通关 {self.completed_games} 款游戏"
            if self.completed_games
            else "本年度暂无通关游戏"
        )
        self._section_header(
            "通关亮点", subtitle, accent=MINT_DARK, keep_with=34.0
        )
        if not self.completed_list:
            self._empty_note("本年度暂无通关记录，愿新的一年收获更多圆满结局。")
            return
        row_h = 26.0
        for index, item in enumerate(self.completed_list[:200]):
            self._ensure_space(row_h + 4.0)
            row_y = self.y
            title = _as_text(item.get("title")) or "未命名"
            if len(title) > 110:
                title = title[:109].rstrip() + "…"
            date_text = _as_text(item.get("date")) or _format_date(
                item.get("completed_at")
            )
            color = PINK if index % 2 == 0 else LAVENDER
            _draw_card(
                self.cr,
                MARGIN_X,
                row_y,
                CONTENT_WIDTH,
                row_h,
                _lighten(color, 0.10),
                radius=7.0,
                stroke_rgb=_lighten(color, 0.48),
            )
            self.cr.save()
            _set_color(self.cr, ROSE if index % 2 == 0 else LAVENDER_DARK)
            self.cr.arc(MARGIN_X + 13.0, row_y + row_h / 2.0, 2.6, 0.0, 2.0 * math.pi)
            self.cr.fill()
            self.cr.restore()
            title_w = CONTENT_WIDTH - 12.0 - 18.0 - 110.0 - 12.0
            title_layout = self._make_layout(
                self._fit_single_line(title, title_w, 9.0), None, 9.0
            )
            _, title_h = self._layout_size(title_layout)
            self._show_layout(
                title_layout,
                MARGIN_X + 26.0,
                row_y + (row_h - title_h) / 2.0,
                INK,
            )
            date_layout = self._make_layout(
                self._fit_single_line(date_text, 100.0, 8.2),
                100.0,
                8.2,
                align=Pango.Alignment.RIGHT,
            )
            _, date_h = self._layout_size(date_layout)
            self._show_layout(
                date_layout,
                MARGIN_X + CONTENT_WIDTH - 112.0,
                row_y + (row_h - date_h) / 2.0,
                MUTED,
            )
            self.y = row_y + row_h + 4.0
        self.y += 8.0

    # -- AI summary ---------------------------------------------------------

    def _draw_ai_section(self) -> None:
        meta_parts = []
        if self.ai_model:
            meta_parts.append(f"模型：{self.ai_model}")
        if self.ai_ts > 0:
            meta_parts.append(f"生成时间：{_format_datetime(self.ai_ts)}")
        subtitle = " · ".join(meta_parts) if meta_parts else "由 AI 根据年度数据生成"
        self._section_header(
            "AI 年度总结", subtitle, accent=LAVENDER_DARK, keep_with=48.0
        )
        if not self.ai_text:
            self._draw_ai_empty()
            return
        lines = self.ai_text.splitlines()
        if not lines:
            lines = [self.ai_text]
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                self.y += 4.0
                continue
            if self._is_ai_heading(line):
                self._draw_ai_heading(line)
            else:
                self._draw_ai_paragraph(line)

    @staticmethod
    def _is_ai_heading(line: str) -> bool:
        if line.startswith("#"):
            return True
        if line.startswith("【") and "】" in line:
            return line.index("】") <= 40
        return False

    def _draw_ai_heading(self, line: str) -> None:
        cleaned = _HEADING_PREFIX_RE.sub("", line).strip()
        cleaned = cleaned.replace("**", "")
        layout = self._make_layout(
            _markup_line(cleaned), CONTENT_WIDTH - 8.0, 11.2, bold=True, markup=True
        )
        _, height = self._layout_size(layout)
        self._ensure_space(height + 12.0)
        self._show_layout(layout, MARGIN_X + 4.0, self.y, ROSE)
        self.y += height + 6.0

    def _draw_ai_paragraph(self, line: str) -> None:
        layout = self._make_layout(
            _markup_line(line),
            CONTENT_WIDTH - 24.0,
            9.7,
            markup=True,
            spacing=3.0,
        )
        metrics = self._line_metrics(layout)
        if not metrics:
            return
        start = 0
        total_lines = len(metrics)
        while start < total_lines:
            remaining = CONTENT_BOTTOM - self.y
            available = remaining - 16.0
            if available <= 6.0:
                self._start_page()
                continue
            base = metrics[start][0]
            end = start
            while end < total_lines:
                line_top, line_height = metrics[end]
                slice_height = (line_top + line_height) - base
                if slice_height > available and end > start:
                    break
                end += 1
                if slice_height > available:
                    break
            chunk_bottom = metrics[end - 1][0] + metrics[end - 1][1]
            chunk_height = max(1.0, chunk_bottom - base)
            if chunk_height > available and self.y > MARGIN_TOP + 1.0:
                self._start_page()
                continue
            _draw_card(
                self.cr,
                MARGIN_X,
                self.y,
                CONTENT_WIDTH,
                chunk_height + 16.0,
                _lighten(PINK, 0.07),
                radius=9.0,
                stroke_rgb=_lighten(PINK, 0.42),
            )
            self._draw_layout_slice(
                layout,
                MARGIN_X + 12.0,
                self.y + 8.0,
                CONTENT_WIDTH - 24.0,
                metrics,
                start,
                end,
                INK,
            )
            self.y += chunk_height + 16.0 + 6.0
            start = end
            if start < total_lines:
                self._start_page()

    def _draw_ai_empty(self) -> None:
        title_layout = self._make_layout(
            "尚未生成 AI 年度总结", CONTENT_WIDTH - 32.0, 10.4, bold=True
        )
        body_layout = self._make_layout(
            "本报告仅包含年度数据统计。可在年度报告页面配置 AI 并生成总结后重新导出 PDF。",
            CONTENT_WIDTH - 32.0,
            9.0,
            spacing=2.0,
        )
        _, title_h = self._layout_size(title_layout)
        _, body_h = self._layout_size(body_layout)
        card_h = 16.0 + title_h + 6.0 + body_h + 16.0
        self._ensure_space(card_h + 10.0)
        _draw_card(
            self.cr,
            MARGIN_X,
            self.y,
            CONTENT_WIDTH,
            card_h,
            _lighten(LAVENDER, 0.14),
            radius=10.0,
            stroke_rgb=_lighten(LAVENDER, 0.46),
        )
        self._show_layout(
            title_layout, MARGIN_X + 16.0, self.y + 16.0, INK
        )
        self._show_layout(
            body_layout,
            MARGIN_X + 16.0,
            self.y + 16.0 + title_h + 6.0,
            MUTED,
        )
        self.y += card_h + 12.0


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def export_annual_pdf(
    report: dict,
    target_path,
    ai_summary=None,
    generated_at=None,
    *,
    include_covers: bool = True,
) -> Path:
    """Render ``report`` as a multi-page A4 PDF and return the written path.

    ``ai_summary`` accepts a plain text string or the cached summary dict
    (``{"text", "model", "ts", ...}``).  Errors are wrapped in
    :class:`GalManagerError` with ``GM-APDF-0001`` (render) or
    ``GM-APDF-0002`` (path / write).
    """
    report_data = report if isinstance(report, dict) else {}
    target = _validate_target_path(target_path)
    ai_text, ai_model, ai_ts = _normalize_ai_summary(ai_summary, report_data)
    if generated_at is None:
        generated_ts = _normalize_timestamp(None)
    else:
        generated_ts = _normalize_timestamp(generated_at)
    year = _safe_year(report_data.get("year"))

    temp_path: Path | None = None
    try:
        try:
            fd, temp_name = tempfile.mkstemp(
                prefix=".annual-pdf-",
                suffix=".pdf",
                dir=str(target.parent),
            )
            os.close(fd)
            temp_path = Path(temp_name)
        except OSError as exc:
            raise _write_error(
                f"PDF 输出路径不可写：无法创建临时文件（{exc}）",
                stage="annual_pdf.output",
                details={"path": str(target)},
            ) from exc

        try:
            surface = cairo.PDFSurface(
                str(temp_path), PAGE_WIDTH, PAGE_HEIGHT
            )
        except Exception as exc:
            raise _write_error(
                f"PDF 输出文件写入失败：{exc}",
                stage="annual_pdf.output",
                details={"path": str(target)},
            ) from exc

        try:
            try:
                surface.set_metadata(
                    cairo.PDF_METADATA_TITLE, f"{year} 年度报告"
                )
                surface.set_metadata(cairo.PDF_METADATA_CREATOR, "GalManager")
            except Exception:
                pass
            cr = cairo.Context(surface)
            document = _PDFDocument(
                cr,
                report_data,
                ai_text=ai_text,
                ai_model=ai_model,
                ai_ts=ai_ts,
                generated_ts=generated_ts,
                include_covers=include_covers,
            )
            document.render()
            cr.show_page()
            surface.finish()
        except GalManagerError:
            try:
                surface.finish()
            except Exception:
                pass
            raise
        except Exception as exc:
            try:
                surface.finish()
            except Exception:
                pass
            raise _render_error(
                f"PDF 渲染失败：{exc or type(exc).__name__}",
                stage="annual_pdf.render",
                details={"year": year},
            ) from exc

        try:
            if not temp_path.is_file() or temp_path.stat().st_size <= 0:
                raise OSError("生成的 PDF 文件为空")
            os.replace(temp_path, target)
            temp_path = None
        except OSError as exc:
            raise _write_error(
                f"PDF 文件保存失败：{exc}",
                stage="annual_pdf.output",
                details={"path": str(target)},
            ) from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return target
