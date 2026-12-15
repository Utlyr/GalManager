"""Playtime statistics page."""

from __future__ import annotations

from gi.repository import Adw, Gtk, Pango

from ..models import format_duration, format_timestamp
from .widgets import CoverImage, clear_container, label


class StatsPage(Adw.NavigationPage):
    def __init__(self, app) -> None:
        super().__init__(title="游玩统计", tag="stats")
        self.app = app

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="游玩统计", subtitle="你的 galgame 时间都花在哪里了"))
        toolbar.add_top_bar(header)

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self._body.set_margin_top(20)
        self._body.set_margin_bottom(32)
        self._body.set_margin_start(22)
        self._body.set_margin_end(22)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(920)
        clamp.set_tightening_threshold(760)
        clamp.set_child(self._body)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(clamp)
        toolbar.set_content(scroller)
        self.set_child(toolbar)

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        clear_container(self._body)
        self._body.append(self._build_tiles())

        daily = self.app.library.daily_totals(14)
        self._body.append(self._build_chart(daily))

        ranking = self._build_ranking()
        if ranking is not None:
            self._body.append(ranking)

        recent = self._build_recent()
        if recent is not None:
            self._body.append(recent)

    # ------------------------------------------------------------------
    def _tile(self, value: str, caption: str) -> Gtk.Widget:
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tile.add_css_class("stat-tile")
        tile.set_hexpand(True)
        value_label = label(value, "stat-value", xalign=0.0)
        value_label.set_ellipsize(Pango.EllipsizeMode.END)
        caption_label = label(caption, "stat-label", xalign=0.0)
        tile.append(value_label)
        tile.append(caption_label)
        return tile

    def _build_tiles(self) -> Gtk.Widget:
        stats = self.app.library.overall_stats()
        games = self.app.library.list_games()
        top_game = max(games, key=lambda g: g.played_seconds, default=None)
        avg_seconds = stats["seconds"] // stats["sessions"] if stats["sessions"] else 0
        top_value = top_game.display_title if top_game and top_game.played_seconds > 0 else "—"
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        row.append(self._tile(str(stats["games"]), "游戏总数"))
        row.append(self._tile(format_duration(stats["seconds"]), "总游玩时长"))
        row.append(self._tile(str(stats["sessions"]), "游玩次数"))
        row.append(self._tile(format_duration(avg_seconds), "平均每次"))
        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        row2.append(self._tile(str(stats.get("completed", 0)), "已通关"))
        row2.append(self._tile(top_value, "游玩时间最长的游戏"))
        row2.append(self._tile(format_duration(top_game.played_seconds) if top_game else "—", "它的游玩时长"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(row)
        box.append(row2)
        return box

    # ------------------------------------------------------------------
    def _build_chart(self, daily: list[tuple[str, int]]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("stat-tile")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        title = label("近 14 天游玩时长", "section-title")
        title.set_hexpand(True)
        header.append(title)
        total = sum(value for _day, value in daily)
        header.append(label(f"合计 {format_duration(total)}", "small", "dim"))
        card.append(header)

        peak = max((value for _day, value in daily), default=0)

        area = Gtk.DrawingArea()
        area.set_content_height(140)
        area.set_hexpand(True)
        area.set_draw_func(self._draw_bars, [value for _day, value in daily], peak)
        card.append(area)

        labels_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, homogeneous=True)
        for index, (day, _value) in enumerate(daily):
            text = day[5:].replace("-", "/") if index % 2 == 0 or index == len(daily) - 1 else ""
            day_label = label(text, "tiny", "faint", xalign=0.5)
            day_label.set_hexpand(True)
            labels_row.append(day_label)
        card.append(labels_row)
        return card

    @staticmethod
    def _draw_bars(area: Gtk.DrawingArea, cr, width: int, height: int, values: list[int], peak: int) -> None:
        import math

        count = max(1, len(values))
        gap = 8.0
        bar_width = max(4.0, (width - gap * (count - 1)) / count)
        base_y = height - 2
        max_height = height - 12

        for index, value in enumerate(values):
            x = index * (bar_width + gap)
            fraction = (value / peak) if peak > 0 else 0.0
            bar_height = max(3.0, max_height * fraction) if value > 0 else 3.0
            y = base_y - bar_height
            radius = min(5.0, bar_width / 2.0, bar_height / 2.0)
            if value > 0:
                cr.set_source_rgba(1.0, 0.365, 0.561, 0.95)
            else:
                cr.set_source_rgba(0.5, 0.5, 0.55, 0.22)
            cr.new_sub_path()
            cr.arc(x + bar_width - radius, y + radius, radius, -math.pi / 2, 0)
            cr.arc(x + bar_width - radius, base_y - radius, radius, 0, math.pi / 2)
            cr.arc(x + radius, base_y - radius, radius, math.pi / 2, math.pi)
            cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
            cr.close_path()
            cr.fill()

    # ------------------------------------------------------------------
    def _build_ranking(self) -> Gtk.Widget | None:
        games = [g for g in self.app.library.list_games() if g.played_seconds > 0]
        if not games:
            return None
        games.sort(key=lambda g: g.played_seconds, reverse=True)
        games = games[:8]
        peak = games[0].played_seconds or 1

        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        section.append(label("游玩时长排行", "section-title"))
        for game in games:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("session-row")

            cover = CoverImage(38, 53, 8, seed=game.vndb_id or game.exe_path)
            texture = self.app.cover_texture(game.cover_path) if game.cover_path else None
            if texture is not None:
                cover.set_texture(texture)
            row.append(cover)

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            info.set_hexpand(True)
            info.set_valign(Gtk.Align.CENTER)
            info.append(label(game.display_title, "card-title", lines=1, max_chars=40))

            track = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            track.add_css_class("bar-track")
            track.set_size_request(260, -1)
            fill = Gtk.Box()
            fill.add_css_class("bar-fill")
            fill.set_size_request(max(6, int(260 * game.played_seconds / peak)), -1)
            fill.set_halign(Gtk.Align.START)
            fill.set_hexpand(False)
            track.set_valign(Gtk.Align.CENTER)
            track.append(fill)
            info.append(track)
            row.append(info)

            duration = label(format_duration(game.played_seconds), "dim")
            duration.set_valign(Gtk.Align.CENTER)
            row.append(duration)
            section.append(row)
        return section

    def _build_recent(self) -> Gtk.Widget | None:
        sessions = self.app.library.recent_sessions(12)
        if not sessions:
            return None
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        section.append(label("最近游玩", "section-title"))
        for session, title in sessions:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("session-row")
            left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            left.set_hexpand(True)
            left.append(label(title, "card-title", lines=1, max_chars=40))
            start = format_timestamp(session.started_at, "%Y-%m-%d %H:%M")
            end = format_timestamp(session.ended_at, "%H:%M") if session.ended_at else "—"
            left.append(label(f"{start} → {end}", "tiny", "dim"))
            row.append(left)
            duration = label(format_duration(session.duration), "dim")
            duration.set_valign(Gtk.Align.CENTER)
            row.append(duration)
            section.append(row)
        return section
