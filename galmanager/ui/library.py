"""The main library page: sidebar navigation, overview and game grid."""

from __future__ import annotations

import math

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..models import Game, format_duration
from .card import GameCard, short_playtime
from .widgets import clear_container, label

SORT_MODES: list[tuple[str, str]] = [
    ("recent", "最近游玩"),
    ("playtime", "游玩时长"),
    ("added", "添加时间"),
    ("title", "名称"),
    ("rating", "评分"),
]

NAV_CATEGORIES: list[tuple[str, str, str]] = [
    ("all", "全部游戏", "view-grid-symbolic"),
    ("favorites", "收藏", "starred-symbolic"),
    ("unfinished", "未通关", "checkbox-symbolic"),
    ("completed", "已通关", "object-select-symbolic"),
]

OVERVIEW_TILES: list[tuple[str, str, str, str]] = [
    ("games", "游戏总数", "applications-games-symbolic", "tone-pink"),
    ("playtime", "累计游玩", "clock-symbolic", "tone-lilac"),
    ("completed", "已通关", "object-select-symbolic", "tone-mint"),
    ("favorites", "收藏", "starred-symbolic", "tone-peach"),
]

WHEEL_STEP_PX = 120.0

SIDEBAR_DEFAULT_WIDTH = 200
SIDEBAR_MIN_WIDTH = 160
SIDEBAR_MAX_WIDTH = 420
SIDEBAR_SAVE_DELAY_MS = 180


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
        self._category = "all"
        self._nav_buttons: dict[str, Gtk.Button] = {}
        self._overview_values: dict[str, Gtk.Label] = {}
        self._sidebar_paned: Gtk.Paned | None = None
        self._sidebar_save_source = 0

        # ---- top header (only above the main area) ----------------------
        header = Adw.HeaderBar()
        self._title_widget = Adw.WindowTitle(title="游戏库", subtitle="")
        header.set_title_widget(self._title_widget)

        add_button = Gtk.Button(icon_name="list-add-symbolic")
        add_button.add_css_class("suggested-action")
        add_button.add_css_class("pill")
        add_button.set_tooltip_text("添加游戏（也可以把 .exe 拖进窗口）")
        add_button.connect("clicked", lambda _b: self.app.window.choose_and_add())

        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.add_css_class("pill")
        menu_button.set_tooltip_text("主菜单")
        menu = Gio.Menu()
        menu.append("设置", "win.preferences")
        menu.append("刷新封面", "win.refresh-covers")
        menu.append("关于 GalManager", "win.about")
        menu_button.set_menu_model(menu)

        header.pack_end(menu_button)
        header.pack_end(add_button)

        # ---- overview tiles -------------------------------------------
        self._overview = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._overview.set_homogeneous(True)
        self._overview.set_margin_top(14)
        self._overview.set_margin_bottom(2)
        self._overview.set_margin_start(18)
        self._overview.set_margin_end(18)
        for key, title, icon_name, tone in OVERVIEW_TILES:
            self._overview.append(self._build_overview_tile(key, title, icon_name, tone))

        # ---- filter dock (capsule container) --------------------------
        self._filter_dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._filter_dock.add_css_class("filter-dock")
        self._filter_dock.set_margin_top(10)
        self._filter_dock.set_margin_bottom(8)
        self._filter_dock.set_margin_start(18)
        self._filter_dock.set_margin_end(18)

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text("搜索游戏名称、别名或路径…")
        self._search.set_hexpand(True)
        self._search.add_css_class("pill-search")
        self._search.set_valign(Gtk.Align.CENTER)
        self._search.connect("search-changed", self._on_search_changed)
        self._filter_dock.append(self._search)

        self._sort_caption = Gtk.Label(label="排序")
        self._sort_caption.add_css_class("dock-label")
        self._sort_caption.set_valign(Gtk.Align.CENTER)
        self._filter_dock.append(self._sort_caption)

        self._sort_dropdown = Gtk.DropDown.new_from_strings([name for _key, name in SORT_MODES])
        self._sort_dropdown.set_tooltip_text("排序方式")
        self._sort_dropdown.set_valign(Gtk.Align.CENTER)
        self._sort_dropdown.add_css_class("pill-dropdown")
        self._sort_dropdown.connect("notify::selected", self._on_sort_changed)
        self._filter_dock.append(self._sort_dropdown)

        # ---- game grid (fixed column count from settings) ---------------
        self._grid = Gtk.Grid()
        self._grid.set_column_spacing(10)
        self._grid.set_row_spacing(12)
        self._grid.set_halign(Gtk.Align.CENTER)
        self._grid.set_valign(Gtk.Align.START)
        self._grid.set_margin_top(4)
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

        main_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_content.append(self._overview)
        main_content.append(self._filter_dock)
        main_content.append(self._stack)

        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(header)
        self._toolbar.set_content(main_content)
        self._toolbar.set_hexpand(True)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.add_css_class("library-root")
        paned.add_css_class("sidebar-paned")
        paned.set_wide_handle(True)
        paned.set_resize_start_child(False)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(True)
        paned.set_shrink_end_child(False)
        paned.set_start_child(self._build_sidebar())
        paned.set_end_child(self._toolbar)
        paned.set_position(self._saved_sidebar_width())
        paned.connect("notify::position", self._on_sidebar_position_changed)
        self._sidebar_paned = paned
        self.set_child(paned)

        self._restore_prefs()
        self.refresh()

    # ------------------------------------------------------------------
    # resizable sidebar
    # ------------------------------------------------------------------
    def _saved_sidebar_width(self) -> int:
        try:
            width = int(self.app.settings.get("sidebar_width") or SIDEBAR_DEFAULT_WIDTH)
        except (TypeError, ValueError):
            width = SIDEBAR_DEFAULT_WIDTH
        return max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, width))

    def _on_sidebar_position_changed(self, paned: Gtk.Paned, _pspec) -> None:
        position = paned.get_position()
        clamped = max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, position))
        if clamped != position:
            paned.set_position(clamped)
            return
        if self._sidebar_save_source:
            GLib.source_remove(self._sidebar_save_source)
        self._sidebar_save_source = GLib.timeout_add(
            SIDEBAR_SAVE_DELAY_MS, self._save_sidebar_width
        )

    def _save_sidebar_width(self) -> bool:
        self._sidebar_save_source = 0
        if self._sidebar_paned is None:
            return False
        width = max(
            SIDEBAR_MIN_WIDTH,
            min(SIDEBAR_MAX_WIDTH, self._sidebar_paned.get_position()),
        )
        if self.app.settings.get("sidebar_width") != width:
            self.app.settings.set("sidebar_width", width)
        return False

    def flush_prefs(self) -> None:
        """Persist a pending sidebar width before the window closes."""
        if self._sidebar_save_source:
            GLib.source_remove(self._sidebar_save_source)
            self._sidebar_save_source = 0
        self._save_sidebar_width()

    # ------------------------------------------------------------------
    # sidebar
    # ------------------------------------------------------------------
    def _build_sidebar(self) -> Gtk.Widget:
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sidebar.add_css_class("sidebar")
        sidebar.set_size_request(SIDEBAR_MIN_WIDTH, -1)

        brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        brand.set_margin_top(18)
        brand.set_margin_bottom(14)
        brand.set_margin_start(16)
        brand.set_margin_end(12)
        logo = Gtk.Image.new_from_icon_name("io.github.galmanager.GalManager")
        logo.set_pixel_size(40)
        brand.append(logo)
        brand_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        brand_title = Gtk.Label(label="GalManager", xalign=0.0)
        brand_title.add_css_class("brand-title")
        brand_sub = Gtk.Label(label="Galgame Library", xalign=0.0)
        brand_sub.add_css_class("brand-subtitle")
        brand_text.append(brand_title)
        brand_text.append(brand_sub)
        brand.append(brand_text)
        sidebar.append(brand)

        section = Gtk.Label(label="浏览", xalign=0.0)
        section.add_css_class("sidebar-section")
        section.set_margin_top(6)
        section.set_margin_bottom(2)
        section.set_margin_start(18)
        sidebar.append(section)

        nav_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        nav_box.set_margin_start(10)
        nav_box.set_margin_end(10)
        for key, title, icon_name in NAV_CATEGORIES:
            button = self._make_nav_button(title, icon_name)
            button.connect("clicked", lambda _b, cat=key: self._on_nav_clicked(cat))
            self._nav_buttons[key] = button
            nav_box.append(button)
        sidebar.append(nav_box)

        section_more = Gtk.Label(label="其他", xalign=0.0)
        section_more.add_css_class("sidebar-section")
        section_more.set_margin_top(14)
        section_more.set_margin_bottom(2)
        section_more.set_margin_start(18)
        sidebar.append(section_more)

        extra_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        extra_box.set_margin_start(10)
        extra_box.set_margin_end(10)
        stats_button = self._make_nav_button("游玩统计", "view-list-symbolic")
        stats_button.connect("clicked", lambda _b: self.app.window.show_stats())
        extra_box.append(stats_button)
        prefs_button = self._make_nav_button("设置", "preferences-system-symbolic")
        prefs_button.connect("clicked", lambda _b: self.app.window.show_preferences())
        extra_box.append(prefs_button)
        sidebar.append(extra_box)

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        sidebar.append(spacer)

        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        summary.add_css_class("sidebar-summary")
        summary.set_margin_start(12)
        summary.set_margin_end(12)
        summary.set_margin_bottom(14)
        summary_caption = Gtk.Label(label="已记录游玩时长", xalign=0.0)
        summary_caption.add_css_class("tiny")
        summary_caption.add_css_class("dim")
        summary.append(summary_caption)
        self._sidebar_summary = Gtk.Label(label="0 分钟", xalign=0.0)
        self._sidebar_summary.set_wrap(True)
        self._sidebar_summary.add_css_class("sidebar-total")
        summary.append(self._sidebar_summary)
        sidebar.append(summary)
        return sidebar

    def _make_nav_button(self, text: str, icon_name: str) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("nav-item")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        content.append(icon)
        caption = Gtk.Label(label=text, xalign=0.0)
        caption.set_hexpand(True)
        content.append(caption)
        button.set_child(content)
        return button

    def _on_nav_clicked(self, category: str) -> None:
        if category == self._category:
            return
        self._category = category
        settings = self.app.settings
        settings.set("only_favorites", category == "favorites")
        if category in ("unfinished", "completed"):
            settings.set("completion_filter", category)
        else:
            settings.set("completion_filter", "all")
        self._update_nav_buttons()
        self._rebuild_cards()

    def _update_nav_buttons(self) -> None:
        for key, button in self._nav_buttons.items():
            if key == self._category:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    # ------------------------------------------------------------------
    # overview tiles
    # ------------------------------------------------------------------
    def _build_overview_tile(
        self, key: str, title: str, icon_name: str, tone: str
    ) -> Gtk.Widget:
        tile = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tile.add_css_class("overview-card")
        tile.add_css_class(tone)
        icon_wrap = Gtk.Box()
        icon_wrap.add_css_class("overview-icon")
        icon_wrap.set_size_request(30, 30)
        icon_wrap.set_halign(Gtk.Align.CENTER)
        icon_wrap.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        icon_wrap.append(icon)
        tile.append(icon_wrap)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)
        value = Gtk.Label(label="—", xalign=0.0)
        value.add_css_class("overview-value")
        value.set_ellipsize(Pango.EllipsizeMode.END)
        caption = Gtk.Label(label=title, xalign=0.0)
        caption.add_css_class("overview-label")
        text_box.append(value)
        text_box.append(caption)
        tile.append(text_box)
        self._overview_values[key] = value
        return tile

    def _update_overview(
        self, total_seconds: int, completed: int, favorites: int
    ) -> None:
        total = len(self._games)
        self._overview_values["games"].set_label(str(total))
        self._overview_values["playtime"].set_label(
            short_playtime(total_seconds) if total_seconds > 0 else "0 分钟"
        )
        self._overview_values["completed"].set_label(str(completed))
        self._overview_values["favorites"].set_label(str(favorites))
        self._sidebar_summary.set_label(
            format_duration(total_seconds) if total_seconds > 0 else "0 分钟"
        )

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
        if settings.get("only_favorites"):
            self._category = "favorites"
        elif settings.get("completion_filter") == "unfinished":
            self._category = "unfinished"
        elif settings.get("completion_filter") == "completed":
            self._category = "completed"
        else:
            self._category = "all"
        self._update_nav_buttons()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().casefold()
        self._rebuild_cards()

    def _on_sort_changed(self, dropdown: Gtk.DropDown, _param) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(SORT_MODES):
            self.app.settings.set("sort_mode", SORT_MODES[index][0])
        self._rebuild_cards()

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._games = self.app.library.list_games()
        total_seconds = sum(game.played_seconds for game in self._games)
        completed_count = sum(1 for game in self._games if game.completed)
        favorites_count = sum(1 for game in self._games if game.favorite)
        subtitle = f"{len(self._games)} 个游戏"
        if completed_count:
            subtitle += f" · 已通关 {completed_count}"
        if total_seconds:
            subtitle += f" · 共 {format_duration(total_seconds)}"
        self._title_widget.set_subtitle(subtitle)
        self._update_overview(total_seconds, completed_count, favorites_count)
        has_games = bool(self._games)
        self._filter_dock.set_visible(has_games)
        self._overview.set_visible(has_games)
        self._rebuild_cards()

    def _filtered_sorted(self) -> list[Game]:
        games = self._games
        if self._category == "favorites":
            games = [game for game in games if game.favorite]
        elif self._category == "completed":
            games = [game for game in games if game.completed]
        elif self._category == "unfinished":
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
        cell_width = GameCard.FRAME_WIDTH
        grid_width = columns * cell_width + (columns - 1) * 10 + 36
        self._clamp.set_maximum_size(max(1080, grid_width))
        self._clamp.set_tightening_threshold(max(900, grid_width - 88))

    def _category_title(self) -> str:
        for key, title, _icon in NAV_CATEGORIES:
            if key == self._category:
                return title
        return "游戏库"

    def _rebuild_cards(self) -> None:
        self._title_widget.set_title(self._category_title())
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
            if self._category == "completed" and not self._search_text:
                text = "还没有标记为「已通关」的游戏。\n在游戏右键菜单或详情页里可以标记。"
            elif self._category == "favorites" and not self._search_text:
                text = "还没有收藏的游戏。\n在游戏卡片右键菜单或详情页里可以收藏。"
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
