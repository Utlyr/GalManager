"""Selectable list of VNDB search results."""

from __future__ import annotations

from typing import Callable

from gi.repository import Gtk

from ..matcher import Candidate
from ..service import preferred_title, secondary_title
from .widgets import CoverImage, clear_container, label

_CONFIDENCE_TEXT = {
    "high": ("高度匹配", "chip-ok"),
    "medium": ("可能匹配", "chip-warn"),
    "low": ("低相关", "chip-ghost"),
}


class MatchPicker(Gtk.Box):
    """A radio-like list of candidates with covers."""

    def __init__(self, app, on_selected: Callable[[Candidate | None], None] | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self._on_selected = on_selected
        self._candidates: list[Candidate] = []
        self._rows: list[Gtk.ListBoxRow] = []

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.set_activate_on_single_click(True)
        self._listbox.add_css_class("boxed-list")
        self._listbox.add_css_class("results")
        self._listbox.set_valign(Gtk.Align.START)
        self._listbox.connect("row-selected", self._on_row_selected)
        self._listbox.connect("row-activated", lambda *_a: None)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(110)
        scroller.set_max_content_height(330)
        scroller.set_propagate_natural_height(True)
        scroller.set_child(self._listbox)
        scroller.add_css_class("results-frame")
        self.append(scroller)

        self._empty = label(
            "暂时没有候选结果。可以在下方手动搜索，或直接使用填写的名称。",
            "dim",
            "small",
            wrap=True,
        )
        self._empty.set_margin_top(18)
        self._empty.set_margin_bottom(18)
        self._empty.set_halign(Gtk.Align.CENTER)
        self.append(self._empty)
        self._scroller = scroller
        self._scroller.set_visible(False)

    # ------------------------------------------------------------------
    def clear(self) -> None:
        clear_container(self._listbox)
        self._candidates = []
        self._rows = []
        self._update_visibility()

    def set_candidates(self, candidates: list[Candidate]) -> None:
        self.clear()
        for candidate in candidates:
            row = self._build_row(candidate)
            self._candidates.append(candidate)
            self._rows.append(row)
            self._listbox.append(row)
        self._update_visibility()

    def select_index(self, index: int) -> None:
        if 0 <= index < len(self._rows):
            self._listbox.select_row(self._rows[index])
        elif self._rows:
            self._listbox.select_row(self._rows[0])

    def clear_selection(self) -> None:
        self._listbox.unselect_all()

    def selected(self) -> Candidate | None:
        row = self._listbox.get_selected_row()
        if row is None:
            return None
        index = row.get_index()
        if 0 <= index < len(self._candidates):
            return self._candidates[index]
        return None

    def count(self) -> int:
        return len(self._candidates)

    # ------------------------------------------------------------------
    def _update_visibility(self) -> None:
        has_rows = bool(self._rows)
        self._scroller.set_visible(has_rows)
        self._empty.set_visible(not has_rows)

    def _on_row_selected(self, _listbox, row: Gtk.ListBoxRow | None) -> None:
        if self._on_selected is None:
            return
        if row is None:
            self._on_selected(None)
            return
        index = row.get_index()
        self._on_selected(self._candidates[index] if 0 <= index < len(self._candidates) else None)

    def _build_row(self, candidate: Candidate) -> Gtk.ListBoxRow:
        vn = candidate.vn
        row = Gtk.ListBoxRow()
        row.add_css_class("result-row")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(2)
        box.set_margin_bottom(2)

        cover = CoverImage(46, 64, 8, seed=vn.get("id") or "vn")
        cover.set_valign(Gtk.Align.CENTER)
        box.append(cover)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)

        title_text = preferred_title(vn) or (vn.get("title") or "未命名")
        title = label(title_text, "result-row-title", lines=1, max_chars=38)
        text_box.append(title)

        sub_parts: list[str] = []
        secondary = secondary_title(vn)
        if secondary:
            sub_parts.append(secondary)
        year = candidate.year
        if year:
            sub_parts.append(year)
        rating = candidate.rating
        if rating:
            sub_parts.append(f"★ {rating}")
        if vn.get("id"):
            sub_parts.append(str(vn.get("id")))
        sub = label(" · ".join(sub_parts), "small", "dim", lines=1, max_chars=48)
        if secondary:
            sub.set_tooltip_text(secondary)
        text_box.append(sub)
        box.append(text_box)

        conf_text, conf_class = _CONFIDENCE_TEXT.get(candidate.confidence, ("", "chip-ghost"))
        if conf_text:
            chip = label(conf_text, "chip", conf_class, "tiny")
            chip.set_valign(Gtk.Align.CENTER)
            chip.set_tooltip_text(f"匹配度 {int(round(candidate.score * 100))}%")
            box.append(chip)

        row.set_child(box)

        # cover arrives asynchronously
        def deliver(texture) -> None:
            if texture is not None:
                cover.set_texture(texture)

        self.app.ensure_cover(vn, deliver)
        return row
