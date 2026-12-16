"""Playtime statistics page with AI roast card."""

from __future__ import annotations

import math
import time

import cairo

from gi.repository import Adw, Gdk, Gtk, Pango

from ..ai import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    PROMPT_VERSION,
    build_profile,
    markdown_to_pango,
    profile_signature,
    roast_profile,
)
from ..models import Game, format_duration, format_timestamp
from .ai_dialog import AIConfigDialog
from .widgets import CoverImage, clear_container, label, make_clickable, run_async


# Friendly Chinese labels for common, non-explicit VNDB tags. Tags outside
# this allow-list are ignored in the "口味标签" card.
TAG_LABELS: dict[str, str] = {
    "ADV": "文字冒险 ADV",
    "NVL": "小说式 NVL",
    "Visual Novel": "视觉小说",
    "Kinetic Novel": "动态小说",
    "Romance": "恋爱",
    "Pure Love Story": "纯爱",
    "Comedy": "搞笑",
    "Drama": "剧情",
    "Tragedy": "悲剧",
    "Mystery": "悬疑",
    "Horror": "恐怖",
    "Psychological": "心理",
    "Supernatural": "超自然",
    "Fantasy": "奇幻",
    "Sci-Fi": "科幻",
    "Historical": "历史",
    "School": "校园",
    "High School": "校园生活",
    "Slice of Life": "日常",
    "Male Protagonist": "男性主角",
    "Female Protagonist": "女性主角",
    "Adult Protagonist": "成年主角",
    "High School Student Protagonist": "学生主角",
    "Multiple Endings": "多结局",
    "Branching Plot": "分支剧情",
    "Linear Plot": "线性剧情",
    "Episodic Story": "单元剧",
    "Protagonist's Childhood Friend as a Heroine": "青梅竹马",
    "Under the Same Roof": "同居",
    "Flashback": "回忆",
    "Music": "音乐",
    "Nakige": "泣系",
    "Utsuge": "郁系",
    "Moé": "萌系",
    "Moe": "萌系",
    "Tsundere": "傲娇",
    "Yandere": "病娇",
    "Kuudere": "三无",
    "Deredere": "甜妹",
    "White Haired Heroine": "白毛女主",
    "Twin Tail Heroine": "双马尾",
    "Sister Heroine": "妹妹",
    "Teacher Heroine": "老师",
    "Older Heroine": "年上",
    "Younger Heroine": "年下",
    "Non-human Heroine": "非人类女主",
    "Magical Girl": "魔法少女",
    "Time Travel": "时空旅行",
    "Revenge": "复仇",
    "War": "战争",
    "Idol": "偶像",
    "Chuunibyou": "中二",
    "Short": "短篇",
    "Long": "长篇",
    "Voiced Protagonist": "主角配音",
    "Unlockable Gallery": "回想画廊",
    "Insert Songs": "插入曲",
    "Changeable Font": "可换字体",
}

TIERS = [
    ("未开坑", "dist-idle", lambda s: s <= 0),
    ("浅尝", "dist-mint", lambda s: 0 < s < 3 * 3600),
    ("投入", "dist-peach", lambda s: 3 * 3600 <= s < 15 * 3600),
    ("沉迷", "dist-pink", lambda s: 15 * 3600 <= s < 50 * 3600),
    ("肝帝", "dist-lilac", lambda s: s >= 50 * 3600),
]


def _pill_button(text: str, primary: bool = False) -> Gtk.Button:
    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    if primary:
        button.add_css_class("suggested-action")
    return button


def _top_tags(games: list[Game], limit: int = 6) -> list[tuple[str, int, float]]:
    """Aggregate friendly VNDB tags weighted by playtime."""
    weights: dict[str, float] = {}
    counts: dict[str, int] = {}
    for game in games:
        if game.played_seconds <= 0:
            continue
        seen: set[str] = set()
        for tag in game.meta.get("tags") or []:
            if not isinstance(tag, dict) or tag.get("spoiler"):
                continue
            name = str(tag.get("name") or "").strip()
            if not name or name in seen:
                continue
            try:
                rating = float(tag.get("rating") or 0)
            except (TypeError, ValueError):
                rating = 0.0
            if rating < 2.0 or name not in TAG_LABELS:
                continue
            seen.add(name)
            weights[name] = weights.get(name, 0.0) + game.played_seconds + 1800.0
            counts[name] = counts.get(name, 0) + 1
    ranked = sorted(weights.items(), key=lambda item: item[1], reverse=True)[:limit]
    if not ranked:
        return []
    top = ranked[0][1] or 1.0
    return [
        (TAG_LABELS[name], counts[name], weight / top * 100.0)
        for name, weight in ranked
    ]


class StatsPage(Adw.NavigationPage):
    def __init__(self, app) -> None:
        super().__init__(title="游玩统计", tag="stats")
        self.app = app
        self._roast_body: Gtk.Box | None = None
        self._roast_loading = False
        self._roast_error = ""
        self._roast_generation = 0
        self._current_games = 0
        self._profile_signature = ""

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="游玩统计", subtitle="你的 galgame 时间都花在哪里了")
        )
        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("刷新统计")
        refresh_button.add_css_class("flat")
        refresh_button.connect("clicked", lambda _b: self.refresh())
        header.pack_end(refresh_button)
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

    # ------------------------------------------------------------------
    # page assembly
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        clear_container(self._body)
        self._roast_body = None
        games = self.app.library.list_games()
        stats = self.app.library.overall_stats()
        daily = self.app.library.daily_totals(14)
        sessions = self.app.library.recent_sessions(10)
        habits = self.app.library.play_habits()

        profile = build_profile(games, stats)
        self._current_games = len(games)
        self._profile_signature = profile_signature(profile)

        self._body.append(self._build_hero(games, stats))
        self._body.append(self._build_overview(games, stats, habits))

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        left.set_hexpand(True)
        left.set_size_request(420, -1)
        left.append(self._build_chart(daily))
        ranking = self._build_ranking(games)
        if ranking is not None:
            left.append(ranking)
        recent = self._build_recent(sessions, games)
        if recent is not None:
            left.append(recent)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        right.set_size_request(350, -1)
        right.set_hexpand(False)
        right.set_valign(Gtk.Align.START)
        right.append(self._build_ai_card())
        right.append(self._build_habits(habits))
        right.append(self._build_distribution(games))
        tags = self._build_tags(games)
        if tags is not None:
            right.append(tags)

        columns.append(left)
        columns.append(right)
        self._body.append(columns)

    # ------------------------------------------------------------------
    # hero + overview tiles
    # ------------------------------------------------------------------
    @staticmethod
    def _quip(games: list[Game], stats: dict) -> str:
        if not games:
            return "先去添加一部游戏，这里才会开始有故事。"
        hours = stats["seconds"] / 3600.0
        if hours >= 100:
            return "这个时长，已经没人敢叫你云玩家了。"
        if hours >= 30:
            return "资深鉴赏家认证，坑挖得相当有深度。"
        if stats["completed"] == 0 and hours > 0:
            return "时长在涨，通关数为零——电子盆栽养成中。"
        if hours > 0:
            return "时间都花在了刀刃（美少女）上。"
        return "库里已经躺好了，就等你翻牌子。"

    def _build_hero(self, games: list[Game], stats: dict) -> Gtk.Widget:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        hero.add_css_class("stats-hero")

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        text.set_hexpand(True)
        text.set_valign(Gtk.Align.CENTER)
        eyebrow = label("GALGAME 档案", "hero-eyebrow")
        text.append(eyebrow)

        seconds = int(stats.get("seconds") or 0)
        if not games:
            headline = "还没有开始记录"
        elif seconds >= 3600:
            headline = f"你在 Galgame 世界已投入 {seconds / 3600.0:.1f} 小时"
        elif seconds > 0:
            headline = f"你已经累计游玩 {format_duration(seconds)}"
        else:
            headline = "游戏已经入库，故事还没开始"
        title = label(headline, "stats-hero-title", wrap=True)
        text.append(title)

        played = sum(1 for game in games if game.played_seconds > 0)
        best = max(games, key=lambda g: g.played_seconds, default=None)
        facts = [
            f"{len(games)} 部作品",
            f"已游玩 {played} 部",
            f"通关 {stats.get('completed', 0)} 部",
            f"收藏 {stats.get('favorites', 0)} 部",
        ]
        if best is not None and best.played_seconds > 0:
            facts.append(f"时长担当「{best.display_title}」")
        text.append(label(" · ".join(facts), "small", "dim", wrap=True))
        text.append(label(self._quip(games, stats), "small", "hero-quip", wrap=True))

        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        art.set_valign(Gtk.Align.CENTER)
        art.set_halign(Gtk.Align.CENTER)
        art.add_css_class("hero-art")
        icon = Gtk.Image.new_from_icon_name("applications-games-symbolic")
        icon.set_pixel_size(36)
        icon.set_halign(Gtk.Align.CENTER)
        icon.add_css_class("hero-icon")
        art.append(icon)
        art.append(label("GalManager", "tiny", "dim", xalign=0.5))

        hero.append(text)
        hero.append(art)
        return hero

    def _overview_tile(
        self, icon_name: str, value: str, caption: str, sub: str, tone: str
    ) -> Gtk.Widget:
        tile = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tile.add_css_class("overview-card")
        tile.add_css_class(tone)
        tile.set_hexpand(True)
        icon_wrap = Gtk.Box()
        icon_wrap.add_css_class("overview-icon")
        icon_wrap.set_size_request(32, 32)
        icon_wrap.set_halign(Gtk.Align.CENTER)
        icon_wrap.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon_wrap.append(icon)
        tile.append(icon_wrap)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)
        value_label = label(value, "overview-value", lines=1)
        value_label.set_tooltip_text(value)
        caption_label = label(caption, "overview-label")
        sub_label = label(sub, "overview-sub", lines=1)
        text_box.append(value_label)
        text_box.append(caption_label)
        text_box.append(sub_label)
        tile.append(text_box)
        return tile

    def _build_overview(
        self, games: list[Game], stats: dict, habits: dict
    ) -> Gtk.Widget:
        total_games = len(games)
        played = [game for game in games if game.played_seconds > 0]
        completed = int(stats.get("completed") or 0)
        favorites = int(stats.get("favorites") or 0)
        completion_rate = completed / total_games * 100 if total_games else 0
        ratings = []
        for game in played:
            rating = game.meta.get("rating")
            if isinstance(rating, (int, float)) and rating:
                ratings.append(float(rating))
        avg_rating = sum(ratings) / len(ratings) if ratings else 0.0
        seconds = int(stats.get("seconds") or 0)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        row1.append(
            self._overview_tile(
                "clock-symbolic",
                format_duration(seconds) if seconds > 0 else "0 分钟",
                "累计游玩",
                f"约 {seconds / 3600.0:.1f} 小时",
                "tone-lilac",
            )
        )
        row1.append(
            self._overview_tile(
                "applications-games-symbolic",
                str(total_games),
                "游戏总数",
                f"已游玩 {len(played)} 部",
                "tone-pink",
            )
        )
        row1.append(
            self._overview_tile(
                "object-select-symbolic",
                str(completed),
                "已通关",
                f"通关率 {completion_rate:.0f}%",
                "tone-mint",
            )
        )
        row1.append(
            self._overview_tile(
                "starred-symbolic",
                str(favorites),
                "收藏",
                f"平均评分 {avg_rating:.1f}" if avg_rating else "暂无评分数据",
                "tone-peach",
            )
        )

        sessions = int(stats.get("sessions") or 0)
        avg_session = habits["average"]
        longest = habits["longest"]
        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        row2.append(
            self._overview_tile(
                "media-playback-start-symbolic",
                str(sessions),
                "游玩次数",
                f"活跃 {habits['active_days']} 天",
                "tone-pink",
            )
        )
        row2.append(
            self._overview_tile(
                "alarm-symbolic",
                format_duration(avg_session) if avg_session > 0 else "—",
                "平均每次",
                "按记录的对局计算",
                "tone-lilac",
            )
        )
        row2.append(
            self._overview_tile(
                "media-record-symbolic",
                format_duration(longest) if longest > 0 else "—",
                "最长单次",
                "一口气玩最久的一次",
                "tone-peach",
            )
        )
        row2.append(
            self._overview_tile(
                "x-office-calendar-symbolic",
                habits["top_weekday"],
                "最活跃星期",
                f"常开玩时段：{habits['top_period']}",
                "tone-mint",
            )
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(row1)
        box.append(row2)
        return box

    # ------------------------------------------------------------------
    # panels
    # ------------------------------------------------------------------
    def _panel(self) -> tuple[Gtk.Box, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("stats-panel")
        return card, card

    def _panel_header(self, title: str, subtitle: str = "") -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_label = label(title, "section-title")
        title_label.set_hexpand(True)
        header.append(title_label)
        if subtitle:
            sub_label = label(subtitle, "tiny", "dim")
            sub_label.set_valign(Gtk.Align.CENTER)
            header.append(sub_label)
        return header

    # ------------------------------------------------------------------
    # daily chart
    # ------------------------------------------------------------------
    def _build_chart(self, daily: list[tuple[str, int]]) -> Gtk.Widget:
        card, _ = self._panel()
        total = sum(value for _day, value in daily)
        active_days = sum(1 for _day, value in daily if value > 0)
        peak_day, peak = max(
            ((day, value) for day, value in daily), key=lambda item: item[1], default=("", 0)
        )
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        titles.append(label("近 14 天游玩活动", "section-title"))
        summary = f"合计 {format_duration(total) if total > 0 else '0 分钟'} · 活跃 {active_days} 天"
        if peak > 0:
            summary += f" · 峰值 {peak_day[5:].replace('-', '/')}（{format_duration(peak)}）"
        titles.append(label(summary, "tiny", "dim", wrap=True))
        header.append(titles)
        card.append(header)

        values = [value for _day, value in daily]
        area = Gtk.DrawingArea()
        area.set_content_height(150)
        area.set_hexpand(True)
        area.set_draw_func(self._draw_bars, values, peak)
        if peak > 0:
            card.append(area)
        else:
            placeholder = Gtk.Box()
            placeholder.set_size_request(-1, 150)
            placeholder.set_halign(Gtk.Align.CENTER)
            placeholder.set_valign(Gtk.Align.CENTER)
            placeholder.append(
                label("最近 14 天没有游玩记录 · 快去开一部吧", "small", "dim", xalign=0.5)
            )
            card.append(placeholder)

        labels_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, homogeneous=True)
        for index, (day, value) in enumerate(daily):
            text = day[5:].replace("-", "/") if index % 2 == 0 or index == len(daily) - 1 else ""
            day_label = label(text, "tiny", "faint", xalign=0.5)
            day_label.set_hexpand(True)
            if value > 0 and value == peak:
                day_label.remove_css_class("faint")
                day_label.add_css_class("accent-text")
            labels_row.append(day_label)
        card.append(labels_row)
        return card

    @staticmethod
    def _rounded_bar(cr, x: float, y: float, width: float, height: float) -> None:
        radius = min(6.0, width / 2.0, height / 2.0)
        cr.new_sub_path()
        cr.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
        cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
        cr.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
        cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
        cr.close_path()

    @classmethod
    def _draw_bars(
        cls, area: Gtk.DrawingArea, cr, width: int, height: int, values: list[int], peak: int
    ) -> None:
        count = max(1, len(values))
        gap = 8.0
        bar_width = max(4.0, (width - gap * (count - 1)) / count)
        base_y = height - 3.0
        max_height = height - 14.0

        # Soft grid lines.
        cr.set_line_width(1.0)
        for frac in (0.25, 0.5, 0.75, 1.0):
            y = base_y - max_height * frac + 0.5
            cr.set_source_rgba(0.5, 0.5, 0.56, 0.12)
            cr.move_to(0.0, y)
            cr.line_to(float(width), y)
            cr.stroke()

        for index, value in enumerate(values):
            x = index * (bar_width + gap)
            if value <= 0:
                cr.set_source_rgba(0.55, 0.55, 0.62, 0.20)
                cls._rounded_bar(cr, x, base_y - 4.0, bar_width, 4.0)
                cr.fill()
                continue
            fraction = value / peak if peak > 0 else 0.0
            bar_height = max(6.0, max_height * fraction)
            y = base_y - bar_height
            gradient = cairo.LinearGradient(0, y, 0, base_y)
            if value == peak:
                gradient.add_color_stop_rgb(0.0, 0.72, 0.63, 1.0)
                gradient.add_color_stop_rgb(1.0, 1.0, 0.56, 0.67)
            else:
                gradient.add_color_stop_rgba(0.0, 0.80, 0.72, 1.0, 0.78)
                gradient.add_color_stop_rgba(1.0, 1.0, 0.68, 0.79, 0.78)
            cr.set_source(gradient)
            cls._rounded_bar(cr, x, y, bar_width, bar_height)
            cr.fill()

    # ------------------------------------------------------------------
    # ranking
    # ------------------------------------------------------------------
    def _cover_widget(self, game: Game, width: int, height: int, radius: int) -> CoverImage:
        cover = CoverImage(
            width, height, radius, seed=game.vndb_id or game.exe_path
        )
        path = game.cover_path
        if path:
            def deliver(texture) -> None:
                if texture is not None:
                    cover.set_texture(texture)

            texture = self.app.cover_thumbnail(path, deliver)
            if texture is not None:
                cover.set_texture(texture)
        return cover

    def _build_ranking(self, games: list[Game]) -> Gtk.Widget | None:
        ranked = [game for game in games if game.played_seconds > 0]
        if not ranked:
            return None
        ranked.sort(key=lambda game: game.played_seconds, reverse=True)
        ranked = ranked[:10]
        peak = ranked[0].played_seconds or 1
        total_all = sum(game.played_seconds for game in games if game.played_seconds > 0) or 1

        card, _ = self._panel()
        card.append(self._panel_header("游玩时长排行", f"前 {len(ranked)} 部 · 按累计时长"))
        for index, game in enumerate(ranked):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("rank-row")
            make_clickable(
                row,
                lambda gid=game.id: self.app.window.show_detail(gid),
                f"查看「{game.display_title}」",
            )

            rank = Gtk.Label(label=str(index + 1))
            rank.add_css_class("rank-badge")
            if index < 3:
                rank.add_css_class(f"rank-top-{index + 1}")
            rank.set_valign(Gtk.Align.CENTER)
            rank.set_size_request(24, -1)
            row.append(rank)

            row.append(self._cover_widget(game, 40, 56, 8))

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            info.set_hexpand(True)
            info.set_valign(Gtk.Align.CENTER)
            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            title_label = label(game.display_title, "card-title", lines=1, max_chars=40)
            title_label.set_hexpand(True)
            title_row.append(title_label)
            if game.completed:
                done = label("✓ 通关", "tiny", "accent-text")
                done.set_valign(Gtk.Align.CENTER)
                title_row.append(done)
            if game.favorite:
                fav = label("♥", "tiny", "accent-text")
                fav.set_valign(Gtk.Align.CENTER)
                title_row.append(fav)
            info.append(title_row)

            bar = Gtk.ProgressBar()
            bar.set_show_text(False)
            bar.set_fraction(max(0.0, min(1.0, game.played_seconds / peak)))
            bar.add_css_class("rank-progress")
            bar.set_valign(Gtk.Align.CENTER)
            info.append(bar)
            row.append(info)

            right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            right.set_valign(Gtk.Align.CENTER)
            duration = label(format_duration(game.played_seconds), "dim")
            duration.set_xalign(1.0)
            right.append(duration)
            share = label(f"{game.played_seconds / total_all * 100:.1f}%", "tiny", "faint")
            share.set_xalign(1.0)
            right.append(share)
            row.append(right)
            card.append(row)
        return card

    # ------------------------------------------------------------------
    # recent sessions
    # ------------------------------------------------------------------
    def _build_recent(
        self, sessions: list[tuple], games: list[Game]
    ) -> Gtk.Widget | None:
        if not sessions:
            return None
        by_id = {game.id: game for game in games}
        card, _ = self._panel()
        card.append(self._panel_header("最近游玩", f"最近 {len(sessions)} 条记录"))
        for session, title in sessions:
            game = by_id.get(session.game_id)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("recent-row")
            if game is not None:
                make_clickable(
                    row,
                    lambda gid=game.id: self.app.window.show_detail(gid),
                    f"查看「{game.display_title}」",
                )
                row.append(self._cover_widget(game, 32, 45, 7))
            left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            left.set_hexpand(True)
            left.set_valign(Gtk.Align.CENTER)
            display_title = game.display_title if game is not None else title
            left.append(label(display_title, "card-title", lines=1, max_chars=42))
            if session.source == "potatovn":
                when = f"{format_timestamp(session.started_at, '%Y-%m-%d')} · PotatoVN 日汇总"
            else:
                start = format_timestamp(session.started_at, "%Y-%m-%d %H:%M")
                end = format_timestamp(session.ended_at, "%H:%M") if session.ended_at else "—"
                when = f"{start} → {end}"
            left.append(label(when, "tiny", "dim"))
            if session.note:
                note_line = label(
                    f"备注：{session.note}", "tiny", "faint", lines=1, max_chars=48
                )
                note_line.set_tooltip_text(session.note)
                left.append(note_line)
            row.append(left)
            duration = label(format_duration(session.duration), "dim")
            duration.set_valign(Gtk.Align.CENTER)
            row.append(duration)
            card.append(row)
        return card

    # ------------------------------------------------------------------
    # AI roast card
    # ------------------------------------------------------------------
    def _build_ai_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("ai-card")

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

        title = label("AI 锐评", "section-title")
        title.set_hexpand(True)
        title.set_valign(Gtk.Align.CENTER)
        header.append(title)

        badge = label("毒舌预警", "chip", "chip-accent")
        badge.set_valign(Gtk.Align.CENTER)
        header.append(badge)

        config_button = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
        config_button.set_tooltip_text("配置 AI 接口")
        config_button.add_css_class("flat")
        config_button.set_valign(Gtk.Align.CENTER)
        config_button.connect("clicked", lambda _b: self._open_ai_config())
        header.append(config_button)
        card.append(header)

        self._roast_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._roast_body.set_margin_top(10)
        card.append(self._roast_body)
        self._rebuild_roast_card()
        return card

    def _rebuild_roast_card(self) -> None:
        body = self._roast_body
        if body is None:
            return
        clear_container(body)
        settings = self.app.settings
        base_url = str(settings.get("ai_base_url") or "").strip()
        model = str(settings.get("ai_model") or "").strip()
        api_key = str(settings.get("ai_api_key") or "").strip()
        configured = bool(base_url and model and api_key)
        if configured:
            caption = f"模型 {model} · 仅上传游戏名与游玩时长"
        else:
            caption = "尚未配置 OpenAI 兼容接口"
        body.append(label(caption, "tiny", "dim", wrap=True))

        if self._roast_loading:
            loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            loading.add_css_class("ai-loading")
            spinner = Gtk.Spinner()
            spinner.set_valign(Gtk.Align.CENTER)
            spinner.start()
            loading.append(spinner)
            message = label(
                "AI 正在翻阅你的游戏记录，憋大招中…", "small", "dim", wrap=True
            )
            message.set_hexpand(True)
            loading.append(message)
            body.append(loading)
            return

        if self._roast_error:
            error_label = label(
                self._roast_error, "small", "error", wrap=True, selectable=True
            )
            error_label.add_css_class("ai-error")
            body.append(error_label)

        cached = settings.get("ai_roast")
        text = ""
        ts = 0
        signature = ""
        old_model = ""
        prompt_version = 0
        if isinstance(cached, dict):
            text = str(cached.get("text") or "").strip()
            try:
                ts = int(cached.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0
            signature = str(cached.get("signature") or "")
            old_model = str(cached.get("model") or "")
            try:
                prompt_version = int(cached.get("prompt_version") or 0)
            except (TypeError, ValueError):
                prompt_version = 0

        if text:
            result = label("", "ai-result", wrap=True, selectable=True)
            result.set_markup(markdown_to_pango(text))
            result.set_xalign(0.0)
            result.set_hexpand(True)
            body.append(result)
            bits: list[str] = []
            if ts:
                bits.append(f"生成于 {format_timestamp(ts, '%m-%d %H:%M')}")
            if old_model:
                bits.append(old_model)
            if signature and self._profile_signature and signature != self._profile_signature:
                bits.append("游戏数据已变化，可重新锐评")
            if prompt_version != PROMPT_VERSION:
                bits.append("提示词已升级为更严厉版本，点「重新锐评」体验")
            if bits:
                body.append(label(" · ".join(bits), "tiny", "faint", wrap=True))
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            actions.set_margin_top(2)
            regenerate = _pill_button("重新锐评", primary=True)
            regenerate.connect("clicked", lambda _b: self._start_roast())
            actions.append(regenerate)
            copy_button = _pill_button("复制")
            copy_button.connect("clicked", lambda _b, value=text: self._copy_roast(value))
            actions.append(copy_button)
            body.append(actions)
            body.append(
                label("内容由 AI 生成，仅供娱乐。", "tiny", "faint", wrap=True)
            )
            return

        body.append(
            label(
                "把你的游戏库和游玩时长交给 AI，换一份毫不留情的成分鉴定。\n"
                "只上传游戏名、游玩时长、通关/收藏状态、评分与标签。",
                "small",
                "dim",
                wrap=True,
            )
        )
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_margin_top(2)
        if not configured:
            configure = _pill_button("配置 AI 接口", primary=True)
            configure.connect("clicked", lambda _b: self._open_ai_config())
            actions.append(configure)
            prefs = _pill_button("打开设置")
            prefs.connect("clicked", lambda _b: self.app.window.show_preferences())
            actions.append(prefs)
        elif self._current_games == 0:
            body.append(label("先添加游戏再来接受锐评吧。", "small", "dim", wrap=True))
        else:
            start = _pill_button("开始锐评", primary=True)
            start.connect("clicked", lambda _b: self._start_roast())
            actions.append(start)
        if actions.get_first_child() is not None:
            body.append(actions)

    def _open_ai_config(self) -> None:
        dialog = AIConfigDialog(
            self.app, on_saved=lambda: self._rebuild_roast_card()
        )
        parent = self.app.window if self.app.window is not None else self
        dialog.present(parent)

    def _copy_roast(self, text: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            clipboard = display.get_clipboard()
            clipboard.set(text)
            if self.app.window is not None:
                self.app.window.toast("已复制锐评")

    def _start_roast(self) -> None:
        if self._roast_loading:
            return
        settings = self.app.settings
        base_url = str(settings.get("ai_base_url") or "").strip()
        model = str(settings.get("ai_model") or "").strip()
        api_key = str(settings.get("ai_api_key") or "").strip()
        if not (base_url and model and api_key):
            self._open_ai_config()
            return
        games = self.app.library.list_games()
        if not games:
            return
        stats = self.app.library.overall_stats()
        profile = build_profile(games, stats)
        signature = profile_signature(profile)
        self._current_games = len(games)
        self._profile_signature = signature
        self._roast_loading = True
        self._roast_error = ""
        self._roast_generation += 1
        token = self._roast_generation
        self._rebuild_roast_card()

        def work() -> str:
            return roast_profile(
                profile, base_url=base_url, model=model, api_key=api_key
            )

        def done(text: str) -> None:
            if token != self._roast_generation:
                return
            self._roast_loading = False
            self._roast_error = ""
            settings.set(
                "ai_roast",
                {
                    "text": text,
                    "ts": int(time.time()),
                    "signature": signature,
                    "model": model,
                    "prompt_version": PROMPT_VERSION,
                },
            )
            self._rebuild_roast_card()

        def failed(exc: BaseException) -> None:
            if token != self._roast_generation:
                return
            self._roast_loading = False
            self._roast_error = str(exc) or "生成失败"
            self._rebuild_roast_card()

        run_async(work, done, failed)

    # ------------------------------------------------------------------
    # playtime habits
    # ------------------------------------------------------------------
    def _kv_row(self, icon_name: str, caption: str, value: str) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("habit-row")
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(15)
        icon.set_valign(Gtk.Align.CENTER)
        icon.add_css_class("habit-icon")
        row.append(icon)
        caption_label = label(caption, "small", "dim")
        caption_label.set_hexpand(True)
        caption_label.set_valign(Gtk.Align.CENTER)
        row.append(caption_label)
        value_label = label(value, "small")
        value_label.set_valign(Gtk.Align.CENTER)
        value_label.set_xalign(1.0)
        row.append(value_label)
        return row

    def _build_habits(self, habits: dict) -> Gtk.Widget:
        card, _ = self._panel()
        card.append(self._panel_header("开玩习惯", "根据真实启动记录"))
        weekdays = habits["weekdays"]
        names = habits["weekday_names"]
        if any(weekdays):
            area = Gtk.DrawingArea()
            area.set_content_height(62)
            area.set_hexpand(True)
            area.set_draw_func(self._draw_weekdays, weekdays)
            card.append(area)
        labels_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        for index, name in enumerate(names):
            text = name
            label_widget = label(text, "tiny", "faint", xalign=0.5)
            label_widget.set_hexpand(True)
            if any(weekdays) and weekdays[index] == max(weekdays) and weekdays[index] > 0:
                label_widget.remove_css_class("faint")
                label_widget.add_css_class("accent-text")
            labels_row.append(label_widget)
        card.append(labels_row)

        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rows.append(
            self._kv_row("x-office-calendar-symbolic", "最活跃星期", habits["top_weekday"])
        )
        rows.append(
            self._kv_row("clock-symbolic", "常开玩时段", habits["top_period"])
        )
        longest = habits["longest"]
        average = habits["average"]
        rows.append(
            self._kv_row(
                "media-record-symbolic",
                "最长单次",
                format_duration(longest) if longest > 0 else "—",
            )
        )
        rows.append(
            self._kv_row(
                "alarm-symbolic",
                "平均每次",
                format_duration(average) if average > 0 else "—",
            )
        )
        rows.append(
            self._kv_row(
                "view-list-symbolic", "活跃天数", f"{habits['active_days']} 天"
            )
        )
        card.append(rows)
        return card

    @staticmethod
    def _draw_weekdays(area: Gtk.DrawingArea, cr, width: int, height: int, values: list[int]) -> None:
        peak = max(values) if values else 0
        count = max(1, len(values))
        gap = 10.0
        bar_width = max(6.0, (width - gap * (count - 1)) / count)
        base_y = height - 3.0
        max_height = height - 10.0
        top_index = values.index(peak) if peak > 0 and values else -1
        for index, value in enumerate(values):
            x = index * (bar_width + gap)
            if value <= 0 or peak <= 0:
                cr.set_source_rgba(0.55, 0.55, 0.62, 0.18)
                StatsPage._rounded_bar(cr, x, base_y - 4.0, bar_width, 4.0)
                cr.fill()
                continue
            bar_height = max(5.0, max_height * value / peak)
            y = base_y - bar_height
            gradient = cairo.LinearGradient(0, y, 0, base_y)
            if index == top_index:
                gradient.add_color_stop_rgb(0.0, 0.72, 0.63, 1.0)
                gradient.add_color_stop_rgb(1.0, 1.0, 0.56, 0.67)
            else:
                gradient.add_color_stop_rgba(0.0, 0.82, 0.76, 1.0, 0.55)
                gradient.add_color_stop_rgba(1.0, 1.0, 0.74, 0.82, 0.55)
            cr.set_source(gradient)
            StatsPage._rounded_bar(cr, x, y, bar_width, bar_height)
            cr.fill()

    # ------------------------------------------------------------------
    # playtime distribution
    # ------------------------------------------------------------------
    def _build_distribution(self, games: list[Game]) -> Gtk.Widget:
        card, _ = self._panel()
        card.append(self._panel_header("时长分布", "按游戏数量"))
        total = len(games) or 1
        buckets = []
        for name, css_class, predicate in TIERS:
            matched = [game for game in games if predicate(game.played_seconds)]
            buckets.append((name, css_class, len(matched)))
        peak = max((count for _name, _css, count in buckets), default=0) or 1
        for name, css_class, count in buckets:
            row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            caption = label(name, "small")
            caption.set_hexpand(True)
            header.append(caption)
            header.append(
                label(f"{count} 部 · {count / total * 100:.0f}%", "tiny", "dim")
            )
            row_box.append(header)
            bar = Gtk.ProgressBar()
            bar.set_show_text(False)
            bar.set_fraction(count / peak if games else 0.0)
            bar.add_css_class("dist-progress")
            bar.add_css_class(css_class)
            row_box.append(bar)
            card.append(row_box)
        return card

    # ------------------------------------------------------------------
    # favourite tags
    # ------------------------------------------------------------------
    def _build_tags(self, games: list[Game]) -> Gtk.Widget | None:
        tags = _top_tags(games)
        if not tags:
            return None
        card, _ = self._panel()
        card.append(self._panel_header("口味标签 Top", "按时长加权的 VNDB 标签"))
        for name, count, percent in tags:
            row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            caption = label(name, "small")
            caption.set_hexpand(True)
            header.append(caption)
            header.append(label(f"{count} 部", "tiny", "dim"))
            row_box.append(header)
            bar = Gtk.ProgressBar()
            bar.set_show_text(False)
            bar.set_fraction(max(0.0, min(1.0, percent / 100.0)))
            bar.add_css_class("dist-progress")
            bar.add_css_class("tag-mix")
            row_box.append(bar)
            card.append(row_box)
        return card
