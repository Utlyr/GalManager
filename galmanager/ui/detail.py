"""Detail page for a single game."""

from __future__ import annotations

import re

from gi.repository import Adw, Gtk, Pango

from ..models import Game, Session, format_clock, format_duration, format_timestamp
from ..service import secondary_title
from .widgets import (
    CoverImage,
    ImageViewer,
    chip,
    file_texture,
    label,
    make_clickable,
    menu_button,
    open_folder,
    open_uri,
)

_BBCODE = re.compile(r"\[/?(?:b|i|u|s|spoiler|quote|code|center|raw)\]", re.IGNORECASE)
_URL_TAG = re.compile(r"\[url=(?:[^\]]*)\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_URL_BARE = re.compile(r"\[url\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_BRACKET_TAGS = re.compile(r"\[/[^\]]+\]")

_LENGTH_LABELS = {1: "短篇", 2: "短篇", 3: "中等", 4: "长篇", 5: "超长篇"}


def clean_description(text: str) -> str:
    if not text:
        return ""
    text = _URL_TAG.sub(r"\1", text)
    text = _URL_BARE.sub(r"\1", text)
    text = _BBCODE.sub("", text)
    text = _BRACKET_TAGS.sub("", text)
    text = text.replace("\r\n", "\n").strip()
    return text


class GameDetailPage(Adw.NavigationPage):
    def __init__(self, app, game_id: int) -> None:
        super().__init__(title="游戏详情", tag=f"game-{game_id}")
        self.app = app
        self.game_id = game_id
        self._game: Game | None = None
        self._stats: dict = {}
        self._sessions: list[Session] = []
        self._description_expanded = False
        self._timer_label: Gtk.Label | None = None
        self._play_button: Gtk.Button | None = None
        self._stop_button: Gtk.Button | None = None
        self._fav_button: Gtk.ToggleButton | None = None
        self._done_button: Gtk.ToggleButton | None = None

        # ---- header -------------------------------------------------------
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self._fav_button = Gtk.ToggleButton()
        self._fav_button.set_icon_name("starred-symbolic")
        self._fav_button.set_tooltip_text("收藏 / 取消收藏")
        self._fav_button.add_css_class("flat")
        self._fav_button.connect("toggled", self._on_favorite_toggled)
        header.pack_end(self._fav_button)

        self._done_button = Gtk.ToggleButton()
        self._done_button.set_icon_name("object-select-symbolic")
        self._done_button.set_tooltip_text("标记为已通关")
        self._done_button.add_css_class("flat")
        self._done_button.connect("toggled", self._on_completed_toggled)
        header.pack_end(self._done_button)

        header.pack_end(
            menu_button(
                "open-menu-symbolic",
                "更多操作",
                [
                    ("编辑信息", "document-edit-symbolic", lambda: self.app.window.show_edit_dialog(self._game)),
                    ("编辑游玩时长", "document-edit-symbolic", lambda: self.app.window.show_playtime_dialog(self._game)),
                    ("切换通关状态", "object-select-symbolic", lambda: self.app.window.toggle_completed(self._game)),
                    ("重新匹配 VNDB", "edit-find-symbolic", lambda: self.app.window.show_rematch_dialog(self._game)),
                    ("打开游戏文件夹", "folder-open-symbolic", lambda: self.app.window.open_game_folder(self._game)),
                    ("移除游戏", "user-trash-symbolic", lambda: self.app.window.confirm_remove(self._game), "destructive"),
                ],
                css_classes=(),
            )
        )
        toolbar.add_top_bar(header)

        # ---- scrolling body ----------------------------------------------
        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._body.set_margin_top(18)
        self._body.set_margin_bottom(32)
        self._body.set_margin_start(22)
        self._body.set_margin_end(22)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(940)
        clamp.set_tightening_threshold(780)
        clamp.set_child(self._body)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(clamp)

        toolbar.set_content(scroller)
        self.set_child(toolbar)

        self.refresh()

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        game = self.app.library.get_game(self.game_id)
        if game is None:
            return
        self._game = game
        self._stats = self.app.library.game_stats(self.game_id)
        self._sessions = self.app.library.sessions_for(self.game_id, limit=12)
        self.set_title(game.display_title)
        self._fav_button.handler_block_by_func(self._on_favorite_toggled)
        self._fav_button.set_active(bool(game.favorite))
        self._fav_button.handler_unblock_by_func(self._on_favorite_toggled)
        if self._done_button is not None:
            self._done_button.handler_block_by_func(self._on_completed_toggled)
            self._done_button.set_active(bool(game.completed))
            self._done_button.set_tooltip_text(
                "取消已通关标记" if game.completed else "标记为已通关"
            )
            self._done_button.handler_unblock_by_func(self._on_completed_toggled)
        self._rebuild()

    def _clear(self) -> None:
        child = self._body.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self._body.remove(child)
            child = following
        self._timer_label = None
        self._play_button = None
        self._stop_button = None

    def _rebuild(self) -> None:
        game = self._game
        if game is None:
            return
        self._clear()
        self._body.append(self._build_hero(game))

        if self.app.settings.get("show_screenshots"):
            shots = self._build_screenshots(game)
            if shots is not None:
                self._body.append(shots)

        description = clean_description(game.meta.get("description") or "")
        if description:
            self._body.append(self._build_description(description))

        tags = self._build_tags(game)
        if tags is not None:
            self._body.append(tags)

        self._body.append(self._build_sessions())
        self._body.append(self._build_runtime_info(game))
        self.tick()

    # ------------------------------------------------------------------
    def _build_hero(self, game: Game) -> Gtk.Widget:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        hero.add_css_class("hero")

        cover = CoverImage(184, 258, 16, seed=game.vndb_id or game.exe_path, css_class="hero-cover")
        cover.set_valign(Gtk.Align.START)
        texture = self.app.cover_texture(game.cover_path) if game.cover_path else None
        if texture is not None:
            cover.set_texture(texture)
        elif game.vndb_id:
            def deliver(tex) -> None:
                if tex is not None:
                    cover.set_texture(tex)

            self.app.ensure_cover(game.meta, deliver)

        glyph = Gtk.Label(label=(game.display_title or "?")[:1])
        glyph.add_css_class("title-xl")
        glyph.set_opacity(0.5)
        overlay = Gtk.Overlay()
        overlay.set_child(cover)
        if texture is None:
            glyph.set_halign(Gtk.Align.CENTER)
            glyph.set_valign(Gtk.Align.CENTER)
            overlay.add_overlay(glyph)
        make_clickable(
            overlay,
            lambda c=cover: self._show_image(c.get_texture(), game.display_title, "封面"),
            tooltip="点击查看大图",
        )
        hero.append(overlay)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.START)

        title_label = label(game.display_title, "title-xl", wrap=True)
        title_label.set_max_width_chars(24)
        info.append(title_label)

        # secondary titles
        sub_parts: list[str] = []
        secondary = secondary_title(game.meta) if game.vndb_id else ""
        if secondary and secondary != game.display_title:
            sub_parts.append(secondary)
        if game.vndb_id:
            sub_parts.append(f"VNDB {game.vndb_id}")
        if sub_parts:
            sub_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            sub_label = label(" · ".join(sub_parts), "dim", wrap=True)
            sub_label.set_hexpand(True)
            sub_row.append(sub_label)
            info.append(sub_row)

        # chips
        chips_box = Adw.WrapBox()
        chips_box.set_child_spacing(6)
        chips_box.set_line_spacing(6)
        meta = game.meta
        has_chip = False
        if game.vndb_id:
            rating = meta.get("rating")
            if isinstance(rating, (int, float)):
                chips_box.append(chip(f"★ {rating:.1f}", "chip-rating", tooltip="VNDB 用户评分（满分 10）"))
                has_chip = True
            released = meta.get("released") or ""
            if released and released[0].isdigit():
                chips_box.append(chip(f"发售 {released}"))
                has_chip = True
            minutes = meta.get("length_minutes")
            if isinstance(minutes, int) and minutes > 0:
                hours = minutes / 60
                text = f"平均时长 {hours:.1f} 小时" if hours < 100 else f"平均时长 {hours:.0f} 小时"
                chips_box.append(chip(text))
                has_chip = True
            devs = [d for d in (meta.get("developers") or []) if isinstance(d, dict)]
            if devs:
                name = devs[0].get("original") or devs[0].get("name") or ""
                if name:
                    chips_box.append(chip(f"开发商 {name}"))
                    has_chip = True
        if game.completed:
            done_text = "✓ 已通关"
            if game.completed_at:
                done_text += f" {format_timestamp(game.completed_at, '%Y-%m-%d')}"
            chips_box.append(chip(done_text, "chip-ok", tooltip="已标记为通关的作品"))
            has_chip = True
        if game.engine:
            chips_box.append(chip(f"引擎 {game.engine}"))
            has_chip = True
        if not game.vndb_id:
            chips_box.append(chip("未匹配 VNDB", "chip-warn"))
            has_chip = True
        if has_chip:
            info.append(chips_box)

        # actions
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_margin_top(4)
        play = Gtk.Button()
        play.add_css_class("suggested-action")
        play.add_css_class("play-button")
        play_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        play_content.append(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
        play_content.append(Gtk.Label(label="开始游戏"))
        play.set_child(play_content)
        play.connect("clicked", lambda _b: self.app.window.play_game(self._game))
        actions.append(play)
        self._play_button = play

        stop = Gtk.Button()
        stop.add_css_class("destructive-action")
        stop.add_css_class("pill")
        stop.set_tooltip_text("结束游戏进程并记录本次时长")
        stop_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        stop_content.append(Gtk.Image.new_from_icon_name("media-playback-stop-symbolic"))
        stop_content.append(Gtk.Label(label="停止"))
        stop.set_child(stop_content)
        stop.connect("clicked", lambda _b: self.app.window.stop_game(self._game))
        actions.append(stop)
        self._stop_button = stop

        timer = label("", "timer")
        timer.set_valign(Gtk.Align.CENTER)
        timer.set_margin_start(4)
        actions.append(timer)
        self._timer_label = timer
        info.append(actions)

        # stats line
        stats = self._stats
        if stats["sessions"] or stats["seconds"] > 0:
            stat_bits = [f"累计 {format_duration(stats['seconds'])}"]
            if stats["sessions"]:
                stat_bits.append(f"{stats['sessions']} 次游玩")
            if stats["last"]:
                stat_bits.append(f"上次 {format_timestamp(stats['last'], '%Y-%m-%d %H:%M')}")
        else:
            stat_bits = ["尚未游玩"]
        stats_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        stats_label = label(" · ".join(stat_bits), "small", "dim")
        stats_label.set_valign(Gtk.Align.CENTER)
        stats_row.append(stats_label)
        edit_time = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        edit_time.set_tooltip_text("编辑累计游玩时长")
        edit_time.add_css_class("flat")
        edit_time.set_valign(Gtk.Align.CENTER)
        edit_time.connect("clicked", lambda _b: self.app.window.show_playtime_dialog(self._game))
        stats_row.append(edit_time)
        info.append(stats_row)

        # preflight warnings
        warnings = self.app.launcher.preflight(game)
        if warnings:
            warn = label("⚠ " + "；".join(warnings), "warning-label", "small", wrap=True)
            info.append(warn)

        if not game.vndb_id:
            match_button = Gtk.Button(label="匹配 VNDB 资料")
            match_button.add_css_class("flat")
            match_button.set_halign(Gtk.Align.START)
            match_button.connect("clicked", lambda _b: self.app.window.show_rematch_dialog(self._game))
            info.append(match_button)

        hero.append(info)
        return hero

    # ------------------------------------------------------------------
    def _build_screenshots(self, game: Game) -> Gtk.Widget | None:
        shots = [s for s in (game.meta.get("screenshots") or []) if isinstance(s, dict) and s.get("url")]
        if not shots:
            return None
        allow_suggestive = bool(self.app.settings.get("allow_suggestive"))
        if not allow_suggestive:
            shots = [s for s in shots if (s.get("sexual") or 0) <= 0.8]
        if not shots:
            return None
        # spread the selection: take up to 8 evenly spaced screenshots
        if len(shots) > 8:
            step = len(shots) / 8.0
            shots = [shots[int(i * step)] for i in range(8)]

        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        section.append(label("画面预览", "section-title"))

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_min_content_height(142)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_margin_bottom(4)
        for shot in shots:
            view = CoverImage(240, 135, 11, seed=None, css_class="screenshot")
            holder = Gtk.Box()
            holder.set_valign(Gtk.Align.CENTER)
            holder.append(view)
            make_clickable(
                holder,
                lambda v=view: self._show_image(v.get_texture(), game.display_title, "画面预览"),
                tooltip="点击放大",
            )
            row.append(holder)

            def make_deliver(target: CoverImage):
                def deliver(tex) -> None:
                    if tex is not None:
                        target.set_texture(tex)

                return deliver

            self.app.ensure_image(shot.get("url") or "", make_deliver(view))
        scroller.set_child(row)
        section.append(scroller)
        return section

    def _build_description(self, description: str) -> Gtk.Widget:
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        section.append(label("简介", "section-title"))
        desc = label(description, wrap=True, selectable=True)
        desc.set_lines(7)
        desc.set_ellipsize(Pango.EllipsizeMode.END)
        if self._description_expanded:
            desc.set_lines(-1)
            desc.set_ellipsize(Pango.EllipsizeMode.NONE)
        section.append(desc)

        long_enough = len(description) > 380 or description.count("\n") > 5
        if long_enough:
            toggle = Gtk.Button(label="收起" if self._description_expanded else "展开全部")
            toggle.add_css_class("flat")
            toggle.set_halign(Gtk.Align.START)
            toggle.connect("clicked", self._on_toggle_description)
            section.append(toggle)
        return section

    def _on_toggle_description(self, _button) -> None:
        self._description_expanded = not self._description_expanded
        self._rebuild()

    def _show_image(self, texture, title: str = "", subtitle: str = "") -> None:
        if texture is None:
            return
        ImageViewer(texture, title=title or "图片预览", subtitle=subtitle).present(self.app.window)

    def _build_tags(self, game: Game) -> Gtk.Widget | None:
        raw_tags = [t for t in (game.meta.get("tags") or []) if isinstance(t, dict) and t.get("name")]
        if not raw_tags:
            return None
        raw_tags.sort(key=lambda t: (t.get("rating") or 0), reverse=True)
        chosen = raw_tags[:14]
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        section.append(label("标签", "section-title"))
        wrap = Adw.WrapBox()
        wrap.set_child_spacing(6)
        wrap.set_line_spacing(6)
        for tag in chosen:
            wrap.append(chip(tag["name"]))
        section.append(wrap)
        return section

    # ------------------------------------------------------------------
    def _build_sessions(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="游玩记录")
        if not self._sessions:
            row = Adw.ActionRow()
            row.set_title("还没有游玩记录")
            row.set_subtitle("点击「开始游戏」后，本次时长会自动记录在这里。")
            group.add(row)
            return group

        for session in self._sessions:
            row = Adw.ActionRow()
            if session.source == "potatovn":
                row.set_title(
                    f"{format_timestamp(session.started_at, '%Y-%m-%d')} · PotatoVN 日汇总"
                )
                row.set_subtitle("从 PotatoVN 导入的历史每日游玩时长（无逐次启动时间）")
            else:
                row.set_title(format_timestamp(session.started_at, "%Y-%m-%d %H:%M"))
                start = format_timestamp(session.started_at, "%H:%M")
                end = format_timestamp(session.ended_at, "%H:%M") if session.ended_at else "—"
                row.set_subtitle(f"{start} → {end}")
            duration = label(format_duration(session.duration), "dim")
            duration.set_valign(Gtk.Align.CENTER)
            row.add_suffix(duration)
            group.add(row)
        return group

    def _build_runtime_info(self, game: Game) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="文件与启动设置")
        edit = Gtk.Button(label="编辑")
        edit.add_css_class("flat")
        edit.set_valign(Gtk.Align.CENTER)
        edit.connect("clicked", lambda _b: self.app.window.show_edit_dialog(self._game))
        group.set_header_suffix(edit)

        exe_row = Adw.ActionRow()
        exe_row.set_title("可执行文件")
        exe_row.set_subtitle(game.exe_path)
        exe_row.set_subtitle_selectable(True)
        folder_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        folder_button.set_tooltip_text("打开所在文件夹")
        folder_button.add_css_class("flat")
        folder_button.set_valign(Gtk.Align.CENTER)
        folder_button.connect("clicked", lambda _b: open_folder(game.work_dir or str(game.exe_path.rsplit("/", 1)[0])))
        exe_row.add_suffix(folder_button)
        exe_row.set_activatable_widget(folder_button)
        group.add(exe_row)

        mode_text = "wine start /unix game.exe" if game.launch_mode == "start" else "wine game.exe"
        rows: list[tuple[str, str]] = [("启动方式", mode_text)]
        if game.args:
            rows.append(("启动参数", game.args))
        wine = self.app.launcher.wine_binary(game)
        rows.append(("Wine 可执行文件", game.wine_binary.strip() or f"{wine}（默认）"))
        prefix = self.app.launcher.wine_prefix(game)
        rows.append(("Wine 前缀", prefix or "使用 Wine 默认前缀"))
        rows.append(("语言环境", game.locale or "继承系统设置"))
        if game.engine:
            rows.append(("引擎", game.engine))
        rows.append(("添加时间", format_timestamp(game.added_at, "%Y-%m-%d %H:%M")))
        if game.notes:
            rows.append(("备注", game.notes))

        for name, value in rows:
            row = Adw.ActionRow()
            row.set_title(name)
            row.set_subtitle(value)
            row.set_subtitle_selectable(True)
            group.add(row)

        if game.vndb_id:
            link_row = Adw.ActionRow()
            link_row.set_title("VNDB 页面")
            link_row.set_subtitle(game.vndb_url)
            open_button = Gtk.Button.new_from_icon_name("go-next-symbolic")
            open_button.set_tooltip_text("在浏览器中打开")
            open_button.add_css_class("flat")
            open_button.set_valign(Gtk.Align.CENTER)
            open_button.connect("clicked", lambda _b, url=game.vndb_url: open_uri(url))
            link_row.add_suffix(open_button)
            link_row.set_activatable_widget(open_button)
            group.add(link_row)

        return group

    # ------------------------------------------------------------------
    def _on_favorite_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._game is None:
            return
        self.app.library.update_game(self.game_id, favorite=1 if button.get_active() else 0)
        self.app.window.on_game_changed(self.game_id)

    def _on_completed_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._game is None:
            return
        self.app.window.set_completed(self.game_id, button.get_active())

    def tick(self) -> None:
        if self._game is None or self._timer_label is None:
            return
        running = self.app.launcher.is_running(self.game_id)
        if self._timer_label is not None:
            self._timer_label.set_visible(running)
            if running:
                self._timer_label.set_label(f"● 游玩中 {format_clock(self.app.launcher.elapsed(self.game_id))}")
        if self._stop_button is not None:
            self._stop_button.set_visible(running)
        if self._play_button is not None:
            self._play_button.set_sensitive(not running)
