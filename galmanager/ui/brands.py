"""Brands / companies page: browse games grouped by developer brand."""

from __future__ import annotations

import json

from gi.repository import Adw, Gtk

from ..brands import Brand, collect_brands
from ..ymgal import fetch_ymgal_organization_for_gid
from .card import GameCard
from .motion import stagger_fade_in
from .widgets import (
    CoverImage,
    ImageViewer,
    chip,
    clear_container,
    label,
    make_clickable,
    open_uri,
    run_async,
)


def _brand_logo_overlay(
    app,
    brand: Brand,
    width: int,
    height: int,
    radius: int = 14,
) -> tuple[Gtk.Overlay, CoverImage]:
    view = CoverImage(
        width,
        height,
        radius,
        seed=brand.key or brand.name,
        fit="contain",
        css_class="brand-logo-image",
    )
    glyph = Gtk.Label(label=brand.initial)
    glyph.add_css_class("title-xl")
    glyph.set_opacity(0.55)
    glyph.set_halign(Gtk.Align.CENTER)
    glyph.set_valign(Gtk.Align.CENTER)
    overlay = Gtk.Overlay()
    overlay.set_child(view)
    overlay.add_overlay(glyph)
    if brand.image:
        def deliver(texture, target=view, placeholder=glyph) -> None:
            if texture is not None:
                target.set_texture(texture)
                placeholder.set_visible(False)

        app.ensure_image(brand.image, deliver)
    return overlay, view


class BrandsPage(Adw.NavigationPage):
    def __init__(self, app) -> None:
        super().__init__(title="会社", tag="brands")
        self.app = app
        self._brands: list[Brand] = []
        self._game_count = 0
        self._search_text = ""
        self._overview_values: dict[str, Gtk.Label] = {}
        self._org_sync_active = False
        self._org_sync_attempted = False
        self._motion_level = app.motion_level()

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self._title_widget = Adw.WindowTitle(
            title="会社", subtitle="按品牌 / 开发会社查看游戏"
        )
        header.set_title_widget(self._title_widget)
        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("刷新会社分类")
        refresh_button.add_css_class("flat")
        refresh_button.connect("clicked", lambda _b: self.refresh())
        header.pack_end(refresh_button)
        toolbar.add_top_bar(header)

        self._overview = self._build_overview_strip()
        self._filter_dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._filter_dock.add_css_class("filter-dock")
        self._filter_dock.set_margin_top(10)
        self._filter_dock.set_margin_bottom(8)
        self._filter_dock.set_margin_start(18)
        self._filter_dock.set_margin_end(18)

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text("搜索会社名称或原名…")
        self._search.set_hexpand(True)
        self._search.add_css_class("pill-search")
        self._search.set_valign(Gtk.Align.CENTER)
        self._search.connect("search-changed", self._on_search_changed)
        self._filter_dock.append(self._search)

        self._flow = Adw.WrapBox()
        self._flow.set_child_spacing(14)
        self._flow.set_line_spacing(14)
        self._flow.set_valign(Gtk.Align.START)
        self._flow.set_hexpand(True)
        self._flow.set_margin_top(6)
        self._flow.set_margin_bottom(28)
        self._flow.set_margin_start(18)
        self._flow.set_margin_end(18)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1460)
        clamp.set_tightening_threshold(1120)
        clamp.set_child(self._flow)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_vexpand(True)
        self._scroller.set_child(clamp)

        self._empty_page = Adw.StatusPage()
        self._empty_page.set_icon_name("starred-symbolic")
        self._empty_page.set_title("还没有会社资料")
        self._empty_page.set_description(
            "添加游戏并匹配 VNDB 或月幕资料后，会在这里按会社分类展示。"
        )

        self._nomatch_page = Adw.StatusPage()
        self._nomatch_page.set_icon_name("system-search-symbolic")
        self._nomatch_page.set_title("没有匹配的会社")
        self._nomatch_page.set_description("试试别的关键词。")

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(
            Gtk.StackTransitionType.CROSSFADE
            if self._motion_level != "off"
            else Gtk.StackTransitionType.NONE
        )
        self._stack.set_transition_duration(150)
        self._stack.set_vexpand(True)
        self._stack.add_named(self._empty_page, "empty")
        self._stack.add_named(self._scroller, "grid")
        self._stack.add_named(self._nomatch_page, "nomatch")

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.append(self._overview)
        main.append(self._filter_dock)
        main.append(self._stack)

        toolbar.set_content(main)
        self.set_child(toolbar)
        self.refresh()

    @staticmethod
    def _strip_item(
        key: str,
        title: str,
        icon_name: str,
        tone: str,
        values: dict[str, Gtk.Label],
    ) -> Gtk.Box:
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
        values[key] = value
        caption = Gtk.Label(label=title, xalign=0.0)
        caption.add_css_class("strip-label")
        caption.set_valign(Gtk.Align.CENTER)
        item.append(caption)
        return item

    def _build_overview_strip(self) -> Gtk.Widget:
        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        strip.add_css_class("overview-strip")
        strip.set_margin_top(12)
        strip.set_margin_bottom(2)
        strip.set_margin_start(18)
        strip.set_margin_end(18)
        tiles = [
            ("brands", "会社", "starred-symbolic", "pink"),
            ("games", "游戏", "applications-games-symbolic", "lilac"),
            ("logos", "已收录图标", "image-x-generic-symbolic", "mint"),
        ]
        for index, (key, title, icon_name, tone) in enumerate(tiles):
            if index:
                sep = Gtk.Box()
                sep.add_css_class("overview-sep")
                sep.set_valign(Gtk.Align.CENTER)
                strip.append(sep)
            strip.append(
                self._strip_item(key, title, icon_name, tone, self._overview_values)
            )
        return strip

    def set_motion_level(self, level: str) -> None:
        self._motion_level = level if level in ("off", "subtle", "rich") else "off"
        if hasattr(self, "_stack"):
            self._stack.set_transition_type(
                Gtk.StackTransitionType.CROSSFADE
                if self._motion_level != "off"
                else Gtk.StackTransitionType.NONE
            )

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().casefold()
        self._rebuild_cards()

    def refresh(self) -> None:
        games = self.app.library.list_games()
        self._brands = collect_brands(games)
        self._game_count = len(games)
        self._rebuild_cards()
        self._schedule_org_sync()

    def _schedule_org_sync(self) -> None:
        """Backfill missing YMGAL brand logos for already matched games."""
        if self._org_sync_active or self._org_sync_attempted:
            return
        pending: list[tuple[int, str]] = []
        for game in self.app.library.list_games():
            block = game.meta.get("ymgal") if isinstance(game.meta, dict) else None
            if not isinstance(block, dict):
                continue
            gid = str(block.get("gid") or "").strip()
            if (
                block.get("status") == "ok"
                and gid
                and "organization" not in block
            ):
                pending.append((game.id, gid))
        if not pending:
            return
        self._org_sync_active = True
        self._org_sync_attempted = True

        def work() -> int:
            updated = 0
            for game_id, gid in pending:
                try:
                    org = fetch_ymgal_organization_for_gid(self.app.ymgal, gid)
                except Exception:
                    continue
                fresh = self.app.library.get_game(game_id)
                if fresh is None:
                    continue
                block = fresh.meta.get("ymgal") if isinstance(fresh.meta, dict) else None
                if not isinstance(block, dict) or "organization" in block:
                    continue
                meta = dict(fresh.meta)
                new_block = dict(block)
                new_block["organization"] = org if isinstance(org, dict) else {}
                meta["ymgal"] = new_block
                self.app.library.update_game(
                    game_id, meta_json=json.dumps(meta, ensure_ascii=False)
                )
                updated += 1
            return updated

        def done(updated: int) -> None:
            self._org_sync_active = False
            if updated and self.get_root() is not None:
                self.refresh()

        def failed(_exc: BaseException) -> None:
            self._org_sync_active = False

        run_async(work, done, failed)

    def _matches(self, brand: Brand) -> bool:
        if not self._search_text:
            return True
        haystack = (brand.name, brand.subtitle, brand.org_id)
        return any(self._search_text in value.casefold() for value in haystack if value)

    def _make_brand_card(self, brand: Brand) -> Gtk.Widget:
        button = Gtk.Button()
        button.add_css_class("brand-card")
        button.set_size_request(236, -1)
        button.set_tooltip_text(f"{brand.name} · {len(brand.games)} 部游戏")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_halign(Gtk.Align.FILL)
        box.set_valign(Gtk.Align.CENTER)

        frame = Gtk.Box()
        frame.add_css_class("brand-logo-frame")
        frame.set_halign(Gtk.Align.CENTER)
        frame.set_valign(Gtk.Align.CENTER)
        overlay, _view = _brand_logo_overlay(self.app, brand, 192, 108, 14)
        frame.append(overlay)
        box.append(frame)

        name_label = label(
            brand.name, "brand-card-name", wrap=True, lines=2, xalign=0.5
        )
        name_label.set_max_width_chars(16)
        name_label.set_justify(Gtk.Justification.CENTER)
        box.append(name_label)
        if brand.subtitle:
            subtitle = label(
                brand.subtitle, "brand-card-sub", lines=1, xalign=0.5
            )
            subtitle.set_max_width_chars(18)
            subtitle.set_tooltip_text(brand.subtitle)
            box.append(subtitle)

        count = chip(f"{len(brand.games)} 部游戏", "chip-accent")
        count.set_halign(Gtk.Align.CENTER)
        box.append(count)

        button.set_child(box)
        button.connect(
            "clicked", lambda _b, target=brand: self.app.window.show_brand_games(target)
        )
        return button

    def _rebuild_cards(self) -> None:
        total_brands = len(self._brands)
        logo_count = sum(1 for brand in self._brands if brand.image)
        self._overview_values["brands"].set_label(str(total_brands))
        self._overview_values["games"].set_label(str(self._game_count))
        self._overview_values["logos"].set_label(str(logo_count))
        self._title_widget.set_subtitle(
            f"{total_brands} 家会社 · {self._game_count} 部游戏"
        )
        clear_container(self._flow)

        has_games = self._game_count > 0
        self._overview.set_visible(has_games)
        self._filter_dock.set_visible(has_games)
        if not has_games:
            self._stack.set_visible_child_name("empty")
            return

        visible = [brand for brand in self._brands if self._matches(brand)]
        if not visible:
            self._nomatch_page.set_title("没有匹配的会社")
            self._nomatch_page.set_description("试试别的关键词。")
            self._stack.set_visible_child_name("nomatch")
            return

        cards = []
        for brand in visible:
            card = self._make_brand_card(brand)
            self._flow.append(card)
            cards.append(card)
        if self._motion_level != "off":
            stagger_fade_in(cards, self._motion_level)
        self._stack.set_visible_child_name("grid")


class BrandGamesPage(Adw.NavigationPage):
    def __init__(self, app, brand: Brand) -> None:
        super().__init__(title=brand.name or "会社")
        self.app = app
        self.brand = brand

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        subtitle_parts: list[str] = []
        if brand.subtitle:
            subtitle_parts.append(brand.subtitle)
        subtitle_parts.append(f"{len(brand.games)} 部游戏")
        header.set_title_widget(
            Adw.WindowTitle(
                title=brand.name or "会社",
                subtitle=" · ".join(subtitle_parts),
            )
        )
        if brand.url:
            link_button = Gtk.Button.new_from_icon_name("go-next-symbolic")
            link_button.set_tooltip_text("在月幕 Galgame 查看会社")
            link_button.add_css_class("flat")
            link_button.connect("clicked", lambda _b: open_uri(brand.url))
            header.pack_end(link_button)
        toolbar.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        body.set_margin_top(20)
        body.set_margin_bottom(36)
        body.set_margin_start(28)
        body.set_margin_end(28)
        body.append(self._build_hero(brand))

        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        heading.append(label("收录游戏", "panel-title"))
        count = label(f"{len(brand.games)} 部", "small", "faint")
        count.set_valign(Gtk.Align.CENTER)
        heading.append(count)
        body.append(heading)

        games_wrap = Adw.WrapBox()
        games_wrap.set_child_spacing(12)
        games_wrap.set_line_spacing(12)
        games_wrap.set_valign(Gtk.Align.START)
        games_wrap.set_hexpand(True)
        self.app.preload_covers(game.cover_path for game in brand.games)
        cards: list[GameCard] = []
        for game in brand.games:
            card = GameCard(
                self.app,
                game,
                on_activate=lambda gid=game.id: self.app.window.show_detail(gid),
            )
            games_wrap.append(card)
            cards.append(card)
        motion_level = self.app.motion_level()
        if motion_level != "off":
            stagger_fade_in(cards, motion_level)
        if not brand.games:
            games_wrap.append(
                label("这个会社下暂时没有游戏。", "small", "faint", wrap=True)
            )
        body.append(games_wrap)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1460)
        clamp.set_tightening_threshold(1120)
        clamp.set_child(body)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(clamp)
        toolbar.set_content(scroller)
        self.set_child(toolbar)

    def _build_hero(self, brand: Brand) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        panel.add_css_class("detail-panel")
        panel.add_css_class("tone-pink")
        panel.add_css_class("brand-hero")

        frame = Gtk.Box()
        frame.add_css_class("brand-logo-frame")
        frame.set_valign(Gtk.Align.CENTER)
        overlay, view = _brand_logo_overlay(self.app, brand, 116, 116, 18)
        make_clickable(
            overlay,
            lambda target=view, name=brand.name: self._show_logo(target, name),
            tooltip="点击查看会社图标",
        )
        frame.append(overlay)
        panel.append(frame)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        info.append(
            label(brand.name or "未知品牌", "brand-hero-title", wrap=True)
        )
        if brand.subtitle:
            info.append(label(brand.subtitle, "small", "dim", wrap=True))

        chips = Adw.WrapBox()
        chips.set_child_spacing(6)
        chips.set_line_spacing(6)
        chips.append(chip(f"{len(brand.games)} 部游戏", "chip-accent"))
        if brand.org_id:
            chips.append(chip("月幕会社档案", "chip-ghost"))
        info.append(chips)

        if brand.introduction:
            intro_text = " ".join(brand.introduction.split())
            if len(intro_text) > 140:
                intro_text = intro_text[:140].rstrip() + "…"
            intro = label(intro_text, "small", "dim", wrap=True)
            intro.set_tooltip_text(brand.introduction)
            info.append(intro)

        panel.append(info)
        return panel

    def _show_logo(self, view: CoverImage, name: str) -> None:
        texture = view.get_texture()
        if texture is None:
            return
        ImageViewer(texture, title=name or "会社图标", subtitle="会社图标").present(
            self.app.window
        )
