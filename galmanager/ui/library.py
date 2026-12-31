"""The main library page: sidebar navigation, overview and game grid."""

from __future__ import annotations

import math

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..models import Game, format_duration
from .card import GameCard, short_playtime
from .motion import stagger_fade_in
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

ANNUAL_NAV_ICONS: tuple[str, ...] = (
    "x-office-calendar-symbolic",
    "view-list-symbolic",
)
NAV_ICON_FALLBACK = "view-list-symbolic"


def _icon_available(name: str) -> bool:
    try:
        display = Gdk.Display.get_default()
        if display is None:
            return False
        return bool(Gtk.IconTheme.get_for_display(display).has_icon(name))
    except Exception:
        return False


def resolve_symbolic_icon(
    candidates,
    fallback: str = NAV_ICON_FALLBACK,
    has_icon=None,
) -> str:
    """Pick the first installed symbolic icon; degrade to a stable fallback."""
    fallback = str(fallback or "").strip() or NAV_ICON_FALLBACK
    if has_icon is None:
        has_icon = _icon_available
    for name in candidates or ():
        name = str(name or "").strip()
        if not name:
            continue
        try:
            if has_icon(name):
                return name
        except Exception:
            continue
    return fallback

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
        self._rendered_layout: tuple[int, int, int] | None = None
        self._search_text = ""
        self._category = "all"
        self._nav_buttons: dict[str, Gtk.Button] = {}
        self._overview_values: dict[str, Gtk.Label] = {}
        self._collections: list = []
        self._collections_by_id: dict[int, object] = {}
        self._collection_buttons: dict[int, Gtk.Button] = {}
        self._collection_box: Gtk.Box | None = None
        self._sidebar_paned: Gtk.Paned | None = None
        self._sidebar_save_source = 0
        self._motion_level = app.motion_level()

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
        menu.append("检查失效路径", "win.check-missing-paths")
        menu.append("刷新封面", "win.refresh-covers")
        menu.append("关于 GalManager", "win.about")
        menu_button.set_menu_model(menu)

        header.pack_end(menu_button)
        header.pack_end(add_button)

        # ---- overview strip (compact single row) -----------------------
        self._overview = self._build_overview_strip()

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
        self._stack.set_transition_type(
            Gtk.StackTransitionType.CROSSFADE
            if self._motion_level != "off"
            else Gtk.StackTransitionType.NONE
        )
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

        collections_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        collections_header.set_margin_top(14)
        collections_header.set_margin_bottom(2)
        collections_header.set_margin_start(18)
        collections_header.set_margin_end(8)
        collections_label = Gtk.Label(label="合集", xalign=0.0)
        collections_label.add_css_class("sidebar-section")
        collections_label.set_hexpand(True)
        collections_header.append(collections_label)
        add_collection = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add_collection.add_css_class("flat")
        add_collection.add_css_class("sidebar-add")
        add_collection.set_tooltip_text("新建合集")
        add_collection.connect("clicked", lambda _b: self._prompt_create_collection())
        collections_header.append(add_collection)
        sidebar.append(collections_header)

        self._collection_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._collection_box.set_margin_start(10)
        self._collection_box.set_margin_end(10)
        collections_scroller = Gtk.ScrolledWindow()
        collections_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        collections_scroller.set_propagate_natural_height(True)
        collections_scroller.set_max_content_height(220)
        collections_scroller.set_child(self._collection_box)
        sidebar.append(collections_scroller)

        section_more = Gtk.Label(label="其他", xalign=0.0)
        section_more.add_css_class("sidebar-section")
        section_more.set_margin_top(14)
        section_more.set_margin_bottom(2)
        section_more.set_margin_start(18)
        sidebar.append(section_more)

        extra_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        extra_box.set_margin_start(10)
        extra_box.set_margin_end(10)
        brands_button = self._make_nav_button("会社", "starred-symbolic")
        brands_button.connect("clicked", lambda _b: self.app.window.show_brands())
        extra_box.append(brands_button)
        stats_button = self._make_nav_button("游玩统计", "view-list-symbolic")
        stats_button.connect("clicked", lambda _b: self.app.window.show_stats())
        extra_box.append(stats_button)
        annual_button = self._make_nav_button(
            "年度报告",
            resolve_symbolic_icon(ANNUAL_NAV_ICONS),
        )
        annual_button.connect("clicked", lambda _b: self.app.window.show_annual_report())
        extra_box.append(annual_button)
        prefs_button = self._make_nav_button("设置", "preferences-system-symbolic")
        prefs_button.connect("clicked", lambda _b: self.app.window.show_preferences())
        extra_box.append(prefs_button)
        sidebar.append(extra_box)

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

    def _make_collection_button(self, collection) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("nav-item")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        icon.set_pixel_size(16)
        content.append(icon)
        caption = Gtk.Label(label=collection.name, xalign=0.0)
        caption.set_hexpand(True)
        caption.set_ellipsize(Pango.EllipsizeMode.END)
        caption.set_max_width_chars(14)
        content.append(caption)
        count = Gtk.Label(label=str(collection.game_count))
        count.add_css_class("tiny")
        count.add_css_class("faint")
        count.set_valign(Gtk.Align.CENTER)
        content.append(count)
        button.set_child(content)
        button.set_tooltip_text("右键可重命名或删除合集")
        button.connect(
            "clicked",
            lambda _b, cid=collection.id: self._on_nav_clicked(f"collection:{cid}"),
        )
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_SECONDARY)
        click.connect(
            "pressed",
            lambda _g, _n, x, y, b=button, c=collection: self._show_collection_menu(
                b, c, x, y
            ),
        )
        button.add_controller(click)
        return button

    def _rebuild_collections(self) -> None:
        box = self._collection_box
        if box is None:
            return
        clear_container(box)
        self._collection_buttons.clear()
        for collection in self._collections:
            button = self._make_collection_button(collection)
            self._collection_buttons[collection.id] = button
            box.append(button)
        if not self._collections:
            hint = Gtk.Label(label="还没有合集，点右上角 + 创建", xalign=0.0)
            hint.add_css_class("tiny")
            hint.add_css_class("faint")
            hint.set_margin_start(8)
            hint.set_margin_top(4)
            hint.set_margin_bottom(4)
            box.append(hint)
        self._update_nav_buttons()

    def _prompt_create_collection(self) -> None:
        from .collections import CollectionNameDialog

        def submit(name: str) -> None:
            collection_id = self.app.library.create_collection(name)
            self._category = f"collection:{collection_id}"
            self.app.settings.set("only_favorites", False)
            self.app.settings.set("completion_filter", "all")
            self.refresh()

        CollectionNameDialog(
            self.app, "新建合集", "新建合集", "", submit
        ).present(self.app.window)

    def _rename_collection(self, collection) -> None:
        from .collections import CollectionNameDialog

        def submit(name: str) -> None:
            if self.app.library.rename_collection(collection.id, name):
                self.refresh()

        CollectionNameDialog(
            self.app, "重命名合集", "重命名合集", collection.name, submit
        ).present(self.app.window)

    def _delete_collection(self, collection) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading(f"删除合集「{collection.name}」？")
        dialog.set_body("只会删除这个合集，不会删除其中的游戏、游玩记录或备注。")
        dialog.add_response("cancel", "取消")
        dialog.add_response("delete", "删除合集")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dlg, response) -> None:
            if response != "delete":
                return
            self.app.library.delete_collection(collection.id)
            if self._category == f"collection:{collection.id}":
                self._category = "all"
            self.refresh()
            if self.app.window is not None:
                self.app.window.toast(f"已删除合集「{collection.name}」")

        dialog.connect("response", on_response)
        dialog.present(self.app.window)

    def _show_collection_menu(self, button: Gtk.Button, collection, x: float, y: float) -> None:
        popover = Gtk.Popover()
        popover.set_parent(button)
        popover.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        entries = [
            (
                "重命名合集",
                "document-edit-symbolic",
                lambda: self._rename_collection(collection),
            ),
            (
                "删除合集",
                "user-trash-symbolic",
                lambda: self._delete_collection(collection),
            ),
        ]
        for text, icon_name, callback in entries:
            item = Gtk.Button()
            item.add_css_class("flat")
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            content.append(Gtk.Image.new_from_icon_name(icon_name))
            content.append(Gtk.Label(label=text, xalign=0.0, hexpand=True))
            item.set_child(content)
            if text == "删除合集":
                item.add_css_class("destructive-action")
            item.connect(
                "clicked",
                lambda _b, cb=callback, p=popover: (p.popdown(), cb()),
            )
            box.append(item)
        popover.set_child(box)
        popover.popup()

    def _collection_id(self, category: str) -> int | None:
        if not category.startswith("collection:"):
            return None
        try:
            return int(category.split(":", 1)[1])
        except (TypeError, ValueError):
            return None

    def _on_nav_clicked(self, category: str) -> None:
        cid = self._collection_id(category)
        if cid is not None and cid not in self._collections_by_id:
            return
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
        for cid, button in self._collection_buttons.items():
            if self._category == f"collection:{cid}":
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    # ------------------------------------------------------------------
    # overview strip
    # ------------------------------------------------------------------
    def _build_overview_strip(self) -> Gtk.Widget:
        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        strip.add_css_class("overview-strip")
        strip.set_margin_top(12)
        strip.set_margin_bottom(2)
        strip.set_margin_start(18)
        strip.set_margin_end(18)
        last_key = OVERVIEW_TILES[-1][0]
        for key, title, icon_name, tone in OVERVIEW_TILES:
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            item.add_css_class(f"strip-{tone}")
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(15)
            icon.add_css_class("strip-icon")
            icon.set_valign(Gtk.Align.CENTER)
            item.append(icon)
            value = Gtk.Label(label="—", xalign=0.0)
            value.add_css_class("strip-value")
            value.set_valign(Gtk.Align.CENTER)
            item.append(value)
            self._overview_values[key] = value
            caption = Gtk.Label(label=title, xalign=0.0)
            caption.add_css_class("strip-label")
            caption.set_valign(Gtk.Align.CENTER)
            item.append(caption)
            strip.append(item)
            if key != last_key:
                sep = Gtk.Box()
                sep.add_css_class("overview-sep")
                sep.set_valign(Gtk.Align.CENTER)
                strip.append(sep)
        return strip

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

    def set_motion_level(self, level: str) -> None:
        self._motion_level = level if level in ("off", "subtle", "rich") else "off"
        if hasattr(self, "_stack"):
            self._stack.set_transition_type(
                Gtk.StackTransitionType.CROSSFADE
                if self._motion_level != "off"
                else Gtk.StackTransitionType.NONE
            )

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
        self._collections = self.app.library.list_collections()
        self._collections_by_id = {c.id: c for c in self._collections}
        cid = self._collection_id(self._category)
        if cid is not None and cid not in self._collections_by_id:
            self._category = "all"
        self._rebuild_collections()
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
        window = getattr(self.app, "window", None)
        if window is not None and hasattr(window, "on_library_refreshed"):
            window.on_library_refreshed()

    def _filtered_sorted(self) -> list[Game]:
        games = self._games
        if self._category == "favorites":
            games = [game for game in games if game.favorite]
        elif self._category == "completed":
            games = [game for game in games if game.completed]
        elif self._category == "unfinished":
            games = [game for game in games if not game.completed]
        else:
            cid = self._collection_id(self._category)
            if cid is not None:
                games = [game for game in games if cid in game.collection_ids]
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
            game.notes or "",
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

    # (column spacing, horizontal margin) pairs tried from roomy to tight.
    GRID_METRIC_STEPS: tuple[tuple[int, int], ...] = (
        (10, 18),
        (8, 12),
        (6, 10),
        (4, 8),
    )

    def _available_grid_width(self) -> int:
        width = self.get_width()
        paned = self._sidebar_paned
        if width > 0 and paned is not None:
            return max(0, width - paned.get_position())
        try:
            width = int(self.app.settings.get("window_width") or 1180)
        except (TypeError, ValueError):
            width = 1180
        try:
            sidebar = int(
                self.app.settings.get("sidebar_width") or SIDEBAR_DEFAULT_WIDTH
            )
        except (TypeError, ValueError):
            sidebar = SIDEBAR_DEFAULT_WIDTH
        return max(0, width - sidebar)

    def _grid_layout(self) -> tuple[int, int, int]:
        """Return (columns, column_spacing, margin) that fit the main area."""
        desired = self._columns()
        available = self._available_grid_width()
        cell = GameCard.FRAME_WIDTH
        if available <= 0:
            return desired, self.GRID_METRIC_STEPS[0][0], self.GRID_METRIC_STEPS[0][1]
        for spacing, margin in self.GRID_METRIC_STEPS:
            fit = int((available - 2 * margin + spacing) // (cell + spacing))
            if fit >= desired:
                return desired, spacing, margin
        spacing, margin = self.GRID_METRIC_STEPS[-1]
        fit = int((available - 2 * margin + spacing) // (cell + spacing))
        return max(self.MIN_COLUMNS, min(desired, fit)), spacing, margin

    def _apply_grid_metrics(self, columns: int, spacing: int, margin: int) -> None:
        cell_width = GameCard.FRAME_WIDTH
        grid_width = columns * cell_width + (columns - 1) * spacing + 2 * margin
        self._clamp.set_maximum_size(max(1080, grid_width))
        self._clamp.set_tightening_threshold(max(900, grid_width - 88))

    def _category_title(self) -> str:
        for key, title, _icon in NAV_CATEGORIES:
            if key == self._category:
                return title
        cid = self._collection_id(self._category)
        if cid is not None and cid in self._collections_by_id:
            return self._collections_by_id[cid].name
        return "游戏库"

    def _rebuild_cards(self) -> None:
        self._title_widget.set_title(self._category_title())
        visible = self._filtered_sorted()
        columns, spacing, margin = self._grid_layout()
        self._grid.set_column_spacing(spacing)
        self._grid.set_margin_start(margin)
        self._grid.set_margin_end(margin)
        self._apply_grid_metrics(columns, spacing, margin)
        self._rendered_layout = (columns, spacing, margin)
        clear_container(self._grid)
        self._cards.clear()
        # Start decoding the visible covers in the background before the
        # cards are built, so the GTK main thread never decodes images.
        self.app.preload_covers(game.cover_path for game in visible)

        cards: list[GameCard] = []
        for index, game in enumerate(visible):
            card = GameCard(self.app, game, on_activate=lambda gid=game.id: self.app.window.show_detail(gid))
            self._grid.attach(card, index % columns, index // columns, 1, 1)
            self._cards[game.id] = card
            cards.append(card)
        if self._motion_level != "off":
            stagger_fade_in(cards, self._motion_level)

        if not self._games:
            self._stack.set_visible_child_name("empty")
        elif not visible:
            cid = self._collection_id(self._category)
            if cid is not None and not self._search_text:
                self._nomatch_page.set_title("这个合集还是空的")
                text = (
                    "在游戏详情页或右键菜单里可以把游戏加入这个合集。\n"
                    "也可以点击侧边栏「合集」右侧的 + 新建其他合集。"
                )
            elif self._category == "completed" and not self._search_text:
                self._nomatch_page.set_title("没有匹配的游戏")
                text = "还没有标记为「已通关」的游戏。\n在游戏右键菜单或详情页里可以标记。"
            elif self._category == "favorites" and not self._search_text:
                self._nomatch_page.set_title("没有匹配的游戏")
                text = "还没有收藏的游戏。\n在游戏卡片右键菜单或详情页里可以收藏。"
            else:
                self._nomatch_page.set_title("没有匹配的游戏")
                text = "试试别的关键词，或调整筛选条件。"
            self._nomatch_page.set_description(text)
            self._stack.set_visible_child_name("nomatch")
        else:
            self._stack.set_visible_child_name("grid")

    # ------------------------------------------------------------------
    def tick(self) -> None:
        # Re-fit the grid when the window or sidebar was resized.
        if self._games and self.get_mapped():
            layout = self._grid_layout()
            if layout != self._rendered_layout:
                self._rebuild_cards()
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
