"""Small dialog for configuring the OpenAI-compatible AI roast endpoint."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from ..ai import DEFAULT_BASE_URL, DEFAULT_MODEL
from .widgets import label


class AIConfigDialog(Adw.Dialog):
    def __init__(self, app, on_saved=None) -> None:
        super().__init__()
        self.app = app
        self._on_saved = on_saved
        self.set_title("AI 锐评设置")
        self.set_content_width(540)
        self.set_content_height(420)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="AI 锐评设置", subtitle="OpenAI 兼容接口")
        )
        save_button = Gtk.Button(label="保存")
        save_button.add_css_class("suggested-action")
        save_button.set_tooltip_text("保存 AI 接口配置")
        save_button.connect("clicked", self._on_save)
        header.pack_end(save_button)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            title="接口配置",
            description=(
                "支持任意 OpenAI 协议接口（OpenAI、DeepSeek、Moonshot、硅基流动、"
                "本地 Ollama / LM Studio 等）。配置仅保存在本机 settings.json。"
            ),
        )

        settings = app.settings
        self._base_row = Adw.EntryRow()
        self._base_row.set_title("接口地址（Base URL）")
        self._base_row.set_text(
            str(settings.get("ai_base_url") or DEFAULT_BASE_URL)
        )
        self._base_row.set_tooltip_text(
            "例如 https://api.openai.com/v1 或 https://api.deepseek.com/v1 "
            "（也可以直接填写完整的 /chat/completions 地址）"
        )
        group.add(self._base_row)

        example = label(
            "示例：https://api.openai.com/v1 · https://api.deepseek.com/v1 · http://localhost:11434/v1",
            "tiny",
            "faint",
            wrap=True,
        )
        example.set_margin_start(12)
        group.add(example)

        self._model_row = Adw.EntryRow()
        self._model_row.set_title("模型名称")
        self._model_row.set_text(str(settings.get("ai_model") or DEFAULT_MODEL))
        self._model_row.set_tooltip_text("例如 gpt-4o-mini、deepseek-chat、qwen-plus 等")
        group.add(self._model_row)

        self._key_row = Adw.PasswordEntryRow()
        self._key_row.set_title("API Key")
        self._key_row.set_text(str(settings.get("ai_api_key") or ""))
        group.add(self._key_row)

        privacy = label(
            "生成锐评时只会把游戏名称、游玩时长、通关/收藏状态、评分与标签发送到该接口，"
            "不会上传可执行文件路径、备注或本地文件。",
            "tiny",
            "faint",
            wrap=True,
        )
        privacy.set_margin_start(18)
        privacy.set_margin_end(18)
        privacy.set_margin_top(6)
        privacy.set_margin_bottom(18)

        page.add(group)
        page.set_vexpand(True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(page)
        content.append(privacy)
        toolbar.set_content(content)
        self.set_child(toolbar)

    def _on_save(self, _button) -> None:
        self.app.settings.update(
            {
                "ai_base_url": self._base_row.get_text().strip() or DEFAULT_BASE_URL,
                "ai_model": self._model_row.get_text().strip() or DEFAULT_MODEL,
                "ai_api_key": self._key_row.get_text().strip(),
            }
        )
        if self._on_saved is not None:
            self._on_saved()
        self.close()
