"""GTK widget that renders Markdown notes."""

from __future__ import annotations

from gi.repository import Gtk, Pango

from ..markdown import parse_markdown


class MarkdownView(Gtk.Box):
    def __init__(self, text: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_hexpand(True)
        self.add_css_class("md-view")
        self._build(text)

    @staticmethod
    def _markup_label(markup: str, *css_classes: str) -> Gtk.Label:
        widget = Gtk.Label()
        widget.set_markup(markup)
        widget.set_xalign(0.0)
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        widget.set_selectable(True)
        widget.set_hexpand(True)
        for name in css_classes:
            widget.add_css_class(name)
        return widget

    def _build(self, text: str) -> None:
        blocks = parse_markdown(text)
        for block in blocks:
            if block.kind == "hr":
                separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                separator.add_css_class("md-hr")
                self.append(separator)
            elif block.kind == "code":
                code = Gtk.Label(label=block.text)
                code.set_xalign(0.0)
                code.set_wrap(True)
                code.set_wrap_mode(Pango.WrapMode.CHAR)
                code.set_selectable(True)
                code.set_hexpand(True)
                code.add_css_class("md-code")
                self.append(code)
            elif block.kind == "heading":
                level = max(1, min(block.level, 3))
                self.append(
                    self._markup_label(block.markup, "md-heading", f"md-h{level}")
                )
            elif block.kind == "quote":
                quote = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                quote.add_css_class("md-quote")
                quote.append(
                    self._markup_label(block.markup, "md-quote-text")
                )
                self.append(quote)
            elif block.kind == "list_item":
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.add_css_class("md-list-row")
                marker = Gtk.Label(label=block.marker)
                marker.set_valign(Gtk.Align.START)
                marker.add_css_class("md-list-marker")
                row.append(marker)
                body = self._markup_label(block.markup, "md-paragraph")
                row.append(body)
                if block.level:
                    row.set_margin_start(block.level * 18)
                self.append(row)
            else:
                self.append(self._markup_label(block.markup, "md-paragraph"))
