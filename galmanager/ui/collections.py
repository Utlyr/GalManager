"""Dialogs for creating, renaming and assigning custom collections."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from .widgets import label


class CollectionNameDialog(Adw.Dialog):
    """Ask for a collection name (create or rename)."""

    def __init__(self, app, title: str, heading: str, initial: str, on_submit) -> None:
        super().__init__()
        self.app = app
        self._on_submit = on_submit
        self.set_title(title)
        self.set_content_width(420)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=title))
        toolbar.add_top_bar(header)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_bar.set_margin_top(10)
        action_bar.set_margin_bottom(10)
        action_bar.set_margin_start(16)
        action_bar.set_margin_end(16)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        action_bar.append(spacer)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self.close())
        action_bar.append(cancel)
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title=heading)
        self._entry = Adw.EntryRow()
        self._entry.set_title("合集名称")
        self._entry.set_text(initial or "")
        self._entry.set_show_apply_button(True)
        self._entry.connect("apply", lambda *_a: self._on_save(None))
        group.add(self._entry)
        self._status = label("", "small", "error", wrap=True)
        self._status.set_margin_start(12)
        self._status.set_margin_top(4)
        self._status.set_visible(False)
        group.add(self._status)
        page.add(group)
        toolbar.set_content(page)
        self.set_child(toolbar)
        self.connect("map", lambda *_a: self._entry.grab_focus())

    def _on_save(self, _button) -> None:
        name = self._entry.get_text().strip()
        try:
            self._on_submit(name)
        except ValueError as exc:
            self._status.set_label(str(exc))
            self._status.set_visible(True)
            return
        self.close()


class GameCollectionsDialog(Adw.Dialog):
    """Toggle which custom collections the given game belongs to."""

    def __init__(self, app, game) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.set_title("管理合集")
        self.set_content_width(520)
        self.set_content_height(600)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="管理合集", subtitle=game.display_title)
        )
        close_button = Gtk.Button(label="完成")
        close_button.add_css_class("suggested-action")
        close_button.connect("clicked", lambda _b: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        self._page = page

        create_group = Adw.PreferencesGroup(title="新建合集")
        create_group.set_description("创建后会立即把这款游戏加入该合集")
        self._new_row = Adw.EntryRow()
        self._new_row.set_title("新合集名称")
        add_button = Gtk.Button(label="创建")
        add_button.add_css_class("suggested-action")
        add_button.set_valign(Gtk.Align.CENTER)
        add_button.connect("clicked", lambda _b: self._create_collection())
        self._new_row.add_suffix(add_button)
        self._new_row.connect("apply", lambda *_a: self._create_collection())
        create_group.add(self._new_row)
        self._status = label("", "small", "error", wrap=True)
        self._status.set_margin_start(12)
        self._status.set_margin_top(4)
        self._status.set_visible(False)
        create_group.add(self._status)
        page.add(create_group)

        self._list_group: Adw.PreferencesGroup | None = None

        toolbar.set_content(page)
        self.set_child(toolbar)
        self._reload()

    def _reload(self) -> None:
        if self._list_group is not None:
            self._page.remove(self._list_group)
        group = Adw.PreferencesGroup(title="所属合集")
        group.set_description("一个游戏可以同时属于多个合集，点击开关即可加入或移除")
        self._list_group = group
        self._page.add(group)
        collections = self.app.library.list_collections()
        fresh = self.app.library.get_game(self.game.id)
        membership = set(fresh.collection_ids) if fresh is not None else set()
        if not collections:
            hint = label(
                "还没有合集。在上方输入名称创建一个，例如「2026 通关」「剧情神作」「待补 CG」。",
                "small",
                "faint",
                wrap=True,
            )
            hint.set_margin_start(12)
            hint.set_margin_top(8)
            hint.set_margin_bottom(8)
            group.add(hint)
            return
        for collection in collections:
            row = Adw.SwitchRow()
            row.set_title(collection.name)
            row.set_subtitle(f"{collection.game_count} 个游戏")
            row.set_active(collection.id in membership)
            row.connect(
                "notify::active",
                self._on_switch_toggled,
                collection.id,
            )
            group.add(row)

    def _on_switch_toggled(self, row: Adw.SwitchRow, _pspec, collection_id: int) -> None:
        if row.get_active():
            self.app.library.add_game_to_collection(self.game.id, collection_id)
        else:
            self.app.library.remove_game_from_collection(self.game.id, collection_id)
        if self.app.window is not None:
            self.app.window.on_collections_changed(self.game.id)

    def _create_collection(self) -> None:
        name = self._new_row.get_text().strip()
        try:
            collection_id = self.app.library.create_collection(name)
        except ValueError as exc:
            self._status.set_label(str(exc))
            self._status.set_visible(True)
            return
        self._status.set_visible(False)
        self._new_row.set_text("")
        self.app.library.add_game_to_collection(self.game.id, collection_id)
        if self.app.window is not None:
            self.app.window.on_collections_changed(
                self.game.id, message=f"已创建合集「{name}」"
            )
        self._reload()
