"""GalManager - a local galgame library manager for Linux (Wine)."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")

__version__ = "0.1.0"
APP_ID = "io.github.galmanager.GalManager"
APP_NAME = "GalManager"
APP_TITLE = "GalManager"
