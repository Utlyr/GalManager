"""The main library page: grid of game cards with search and sorting."""

from __future__ import annotations

import math

from gi.repository import Adw, Gdk, Gio, Gtk

from ..models import Game, format_duration
from .card import GameCard
from .widgets import clear_container, label

SORT_MODES: list[tuple[str, str]] = [
    ("recent", "最近游玩"),
    ("playtime", "游玩时长"),
    ("added", "添加时间"),
    ("title", "名称"),
    ("rating", "评分"),
]

COMPLETION_FILTERS: list[tuple[str, str]] = [
    ("all", "全部游戏"),
    ("unfinished", "未通关"),
    ("completed", "已通关"),
]

WHEEL_STEP_PX = 120.0


class _SmoothWheelScroller:
    """Animate discrete mouse-wheel scrolling with a short ease-out.

    Touchpad / touch scrolling (scroll unit SURFACE / KINETIC) is left to
    Gtk.ScrolledWindow so it keeps native smoothness and inertia.
    """

    def __init__(self, scroller: Gtk.ScrolledWindow) -> None:
        self.scroller = scroller
        self.adjustment = scroller.get_vadjustment()
        self._target: float | None = None
        self._tick_id = 0
        self._last_frame = 0

        controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("scroll", self._on_scroll)
        scroller.add_controller(controller)

    def _on_scroll(self, controller, dx: float, dy: float) -> bool:
        if controller.get_unit() != Gdk.ScrollUnit.WHEEL:
            self._cancel()
            return False
        if abs(dx) > abs(dy):
            return False
        adj = self.adjustment
        value = adj.get_value()
        if self._target is None:
            self._target = value
        lower = adj.get_lower()
        upper = max(lower, adj.get_upper() - adj.get_page_size())
        self._target = max(lower, min(upper, self._target + dy * WHEEL_STEP_PX))
        if not self._tick_id:
            self._last_frame = 0
            self._tick_id = self.scroller.add_tick_callback(self._animate)
        return True

    def _cancel(self) -> None:
        if self._tick_id:
            self.scroller.remove_tick_callback(self._tick_id)
            self._tick_id = 0
        self._target = None
        self._last_frame = 0

    def _animate(self, _widget, clock) -> bool:
        adj = self.adjustment
        current = adj.get_value()
        target = self._target
        if target is None:
            self._tick_id = 0
            return False
        diff = target - current
        if abs(diff) < 0.5:
            adj.set_value(target)
            self._tick_id = 0
            self._target = None
            self._last_frame = 0
            return False
        now = clock.get_frame_time()
        if self._last_frame:
            dt = max(0.001, min(0.05, (now - self._last_frame) / 1_000_000.0))
        else:
            dt = 1.0 / 60.0
        self._last_frame = now
        # Exponential ease-out: fast start, gentle settle, frame-rate independent.
        factor = 1.0 - math.exp(-dt * 18.0)
        next_value = current + diff * factor
        # Snap the final fraction to avoid a long tail of sub-pixel updates.
        if abs(target - next_value) < 0.6:
            next_value = target
        adj.set_value(next_value)
        return True


class LibraryPage(Adw.NavigationPage):
    def __init__(self, app) -> None:
        super().__init__(title="游戏库")
        self.app = app
        self._games: list[Game] = []
        self._cards: dict[int, GameCard] = {}
        self._search_text = ""
        self._only_favorites = False

        header = Adw.HeaderBar()
        self._title_widget = Adw.WindowTitle(title="游戏库", subtitle="")
        header.set_title_widget(self._title_widget)

        self._stats_button = Gtk.Button(label="统计")
        self._stats_button.add_css_class("flat")
        self._stats_button.set_tooltip_text("游玩统计")
        self._stats_button.connect("clicked", lambda _b: self.app.window.show_stats())

        add_button = Gtk.Button(icon_name="list-add-symbolic")
        add_button.add_css_class("suggested-action")
        add_button.set_tooltip_text("添加游戏（也可以把 .exe 拖进窗口）")
        add_button.connect("clicked", lambda _b: self.app.window.choose_and_add())

        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_tooltip_text("主菜单")
        menu = Gio.Menu()
        menu.append("设置", "win.preferences")
        menu.append("刷新封面", "win.refresh-covers")
        menu.append("关于 GalManager", "win.about")
        menu_button.set_menu_model(menu)

        # pack_end inserts each new widget to the left of earlier ones
        header.pack_end(menu_button)
        header.pack_end(add_button)
        header.pack_end(self._stats_button)

        # ---- filter bar ------------------------------------------------
        self._filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._filter_bar.set_margin_top(4)
        self._filter_bar.set_margin_bottom(6)
        self._filter_bar.set_margin_start(18)
        self._filter_bar.set_margin_end(18)

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text("搜索游戏…")
        self._search.set_hexpand(True)
        self._search.connect("search-changed", self._on_search_changed)
        self._filter_bar.append(self._search)

        self._sort_dropdown = Gtk.DropDown.new_from_strings([name for _key, name in SORT_MODES])
        self._sort_dropdown.set_tooltip_text("排序方式")
        self._sort_dropdown.set_valign(Gtk.Align.CENTER)
        self._sort_dropdown.connect("notify::selected", self._on_sort_changed)
        self._filter_bar.append(self._sort_dropdown)

        self._completion_dropdown = Gtk.DropDown.new_from_strings(
            [name for _key, name in COMPLETION_FILTERS]
        )
        self._completion_dropdown.set_tooltip_text("按通关状态显示游戏")
        self._completion_dropdown.set_valign(Gtk.Align.CENTER)
        self._completion_dropdown.connect("notify::selected", self._on_completion_filter_changed)
        self._filter_bar.append(self._completion_dropdown)

        self._fav_toggle = Gtk.ToggleButton()
        self._fav_toggle.set_icon_name("starred-symbolic")
        self._fav_toggle.set_tooltip_text("只看收藏")
        self._fav_toggle.connect("toggled", self._on_favorites_toggled)
        self._filter_bar.append(self._fav_toggle)

        # ---- game grid (fixed column count from settings) ---------------
        self._grid = Gtk.Grid()
        self._grid.set_column_spacing(12)
        self._grid.set_row_spacing(12)
        self._grid.set_halign(Gtk.Align.CENTER)
        self._grid.set_valign(Gtk.Align.START)
        self._grid.set_margin_top(6)
        self._grid.set_margin_bottom(24)
        self._grid.set_margin_start(18)
        self._grid.set_margin_end(18)

        self._clamp = Adw.Clamp()
        self._clamp.set_maximum_size(1080)
        self._clamp.set_tightening_threshold(900)
        self._clamp.set_child(self._grid)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_vexpand(True)
        self._scroller.set_child(self._clamp)
        self._smooth_wheel = _SmoothWheelScroller(self._scroller)

        self._grid_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._grid_page.append(self._scroller)

        self._empty_page = self._build_empty_page()
        self._nomatch_page = self._build_nomatch_page()

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(150)
        self._stack.set_vexpand(True)
        self._stack.add_named(self._empty_page, "empty")
        self._stack.add_named(self._grid_page, "grid")
        self._stack.add_named(self._nomatch_page, "nomatch")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self._filter_bar)
        content.append(self._stack)

        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(header)
        self._toolbar.set_content(content)
        self.set_child(self._toolbar)

        self._restore_prefs()
        self.refresh()

    # ------------------------------------------------------------------
    def _build_empty_page(self) -> Gtk.Widget:
        status = Adw.StatusPage()
        status.set_icon_name("applications-games-symbolic")
        status.set_title("还没有游戏")
        status.set_description(
            "选择 galgame 的 .exe 文件添加到库中。\n"
            "GalManager 会自动识别游戏名、匹配 VNDB 资料并记录游玩时长。"
        )
        button = Gtk.Button(label="添加游戏")
        button.add_css_class("suggested-action")
        button.add_css_class("pill")
        button.set_halign(Gtk.Align.CENTER)
        button.connect("clicked", lambda _b: self.app.window.choose_and_add())
        status.set_child(button)
        return status

    def _build_nomatch_page(self) -> Gtk.Widget:
        status = Adw.StatusPage()
        status.set_icon_name("system-search-symbolic")
        status.set_title("没有匹配的游戏")
        status.set_description("试试别的关键词，或调整筛选条件。")
        self._nomatch_page = status
        return status

    # ------------------------------------------------------------------
    def _restore_prefs(self) -> None:
        settings = self.app.settings
        sort_key = settings.get("sort_mode") or "recent"
        for index, (key, _label) in enumerate(SORT_MODES):
            if key == sort_key:
                self._sort_dropdown.set_selected(index)
                break
        completion_key = settings.get("completion_filter") or "all"
        for index, (key, _label) in enumerate(COMPLETION_FILTERS):
            if key == completion_key:
                self._completion_dropdown.set_selected(index)
                break
        self._only_favorites = bool(settings.get("only_favorites"))
        self._fav_toggle.set_active(self._only_favorites)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().casefold()
        self._rebuild_cards()

    def _on_sort_changed(self, dropdown: Gtk.DropDown, _param) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(SORT_MODES):
            self.app.settings.set("sort_mode", SORT_MODES[index][0])
        self._rebuild_cards()

    def _on_favorites_toggled(self, button: Gtk.ToggleButton) -> None:
        self._only_favorites = button.get_active()
        self.app.settings.set("only_favorites", self._only_favorites)
        self._rebuild_cards()

    def _completion_filter(self) -> str:
        index = max(0, self._completion_dropdown.get_selected())
        if index < len(COMPLETION_FILTERS):
            return COMPLETION_FILTERS[index][0]
        return "all"

    def _on_completion_filter_changed(self, dropdown: Gtk.DropDown, _param) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(COMPLETION_FILTERS):
            self.app.settings.set("completion_filter", COMPLETION_FILTERS[index][0])
        self._rebuild_cards()

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._games = self.app.library.list_games()
        total_seconds = sum(game.played_seconds for game in self._games)
        completed_count = sum(1 for game in self._games if game.completed)
        subtitle = f"{len(self._games)} 个游戏"
        if completed_count:
            subtitle += f" · 已通关 {completed_count}"
        if total_seconds:
            subtitle += f" · 共 {format_duration(total_seconds)}"
        self._title_widget.set_subtitle(subtitle)
        self._filter_bar.set_visible(bool(self._games))
        self._stats_button.set_visible(bool(self._games))
        self._rebuild_cards()

    def _filtered_sorted(self) -> list[Game]:
        games = self._games
        if self._only_favorites:
            games = [game for game in games if game.favorite]
        completion_filter = self._completion_filter()
        if completion_filter == "completed":
            games = [game for game in games if game.completed]
        elif completion_filter == "unfinished":
            games = [game for game in games if not game.completed]
        if self._search_text:
            needle = self._search_text
            matched = []
            for game in games:
                if self._matches(game, needle):
                    matched.append(game)
            games = matched
        sort_key = SORT_MODES[max(0, self._sort_dropdown.get_selected())][0]
        if sort_key == "recent":
            games.sort(key=lambda g: (g.last_played or 0, g.added_at or 0), reverse=True)
        elif sort_key == "playtime":
            games.sort(key=lambda g: g.played_seconds, reverse=True)
        elif sort_key == "added":
            games.sort(key=lambda g: g.added_at or 0, reverse=True)
        elif sort_key == "title":
            games.sort(key=lambda g: g.display_title.casefold())
        elif sort_key == "rating":
            games.sort(key=lambda g: (g.meta.get("rating") or 0), reverse=True)
        return games

    def _matches(self, game: Game, needle: str) -> bool:
        meta = game.meta
        haystack = [
            game.title,
            game.display_title,
            game.alt_title,
            meta.get("title") or "",
            game.exe_path,
        ]
        for alias in meta.get("aliases") or []:
            if isinstance(alias, str):
                haystack.append(alias)
        for entry in meta.get("titles") or []:
            if isinstance(entry, dict):
                haystack.append(entry.get("title") or "")
                haystack.append(entry.get("latin") or "")
        return any(needle in value.casefold() for value in haystack if value)

    MIN_COLUMNS = 2
    MAX_COLUMNS = 10

    def _columns(self) -> int:
        try:
            columns = int(self.app.settings.get("grid_columns") or 5)
        except (TypeError, ValueError):
            columns = 5
        return max(self.MIN_COLUMNS, min(self.MAX_COLUMNS, columns))

    def _apply_grid_metrics(self, columns: int) -> None:
        cell_width = GameCard.WIDTH + 14
        grid_width = columns * cell_width + (columns - 1) * 12 + 36
        self._clamp.set_maximum_size(max(1080, grid_width))
        self._clamp.set_tightening_threshold(max(900, grid_width - 88))

    def _rebuild_cards(self) -> None:
        visible = self._filtered_sorted()
        columns = self._columns()
        self._apply_grid_metrics(columns)
        clear_container(self._grid)
        self._cards.clear()
        # Start decoding the visible covers in the background before the
        # cards are built, so the GTK main thread never decodes images.
        self.app.preload_covers(game.cover_path for game in visible)

        for index, game in enumerate(visible):
            card = GameCard(self.app, game, on_activate=lambda gid=game.id: self.app.window.show_detail(gid))
            self._grid.attach(card, index % columns, index // columns, 1, 1)
            self._cards[game.id] = card

        if not self._games:
            self._stack.set_visible_child_name("empty")
        elif not visible:
            if self._completion_filter() == "completed" and not self._search_text:
                if self._only_favorites:
                    text = "收藏中还没有标记为「已通关」的游戏。\n在游戏右键菜单或详情页里可以标记。"
                else:
                    text = "还没有标记为「已通关」的游戏。\n在游戏右键菜单或详情页里可以标记。"
            else:
                text = "试试别的关键词，或调整筛选条件。"
            self._nomatch_page.set_description(text)
            self._stack.set_visible_child_name("nomatch")
        else:
            self._stack.set_visible_child_name("grid")

    # ------------------------------------------------------------------
    def tick(self) -> None:
        # Only running cards need a timer refresh; avoid touching every card
        # once per second while the user is scrolling.
        for game_id in self.app.launcher.running_ids():
            card = self._cards.get(game_id)
            if card is not None:
                card.update_running()

    def update_card(self, game: Game) -> None:
        card = self._cards.get(game.id)
        if card is not None:
            card.refresh(game)
