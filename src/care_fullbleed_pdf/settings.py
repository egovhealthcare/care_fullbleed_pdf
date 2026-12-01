from typing import Any

import environ
from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver

from care_fullbleed_pdf.apps import PLUGIN_NAME

env = environ.Env()

DEFAULTS: dict[str, Any] = {
    # Searched recursively for fonts. fullbleed does not use fontconfig, so without these
    # it falls back to non-embedded base-14 fonts that cannot show non-Latin text.
    "FULLBLEED_FONT_DIRS": ["/usr/share/fonts", "/usr/local/share/fonts"],
}


class PluginSettings:
    """Resolves settings from the plug config, then the environment, then DEFAULTS."""

    def __init__(self, plugin_name: str, defaults: dict[str, Any]) -> None:
        self.plugin_name = plugin_name
        self.defaults = defaults
        self._cached_attrs: set[str] = set()

    def __getattr__(self, attr: str) -> Any:
        if attr not in self.defaults:
            raise AttributeError(f"Invalid setting: '{attr}'")
        default = self.defaults[attr]
        user_settings = getattr(settings, "PLUGIN_CONFIGS", {}).get(self.plugin_name, {})
        if attr in user_settings:
            val = user_settings[attr]
        else:
            val = env(attr, cast=type(default), default=default)
        self._cached_attrs.add(attr)
        setattr(self, attr, val)
        return val

    def reload(self) -> None:
        for attr in self._cached_attrs:
            delattr(self, attr)
        self._cached_attrs.clear()


plugin_settings = PluginSettings(PLUGIN_NAME, DEFAULTS)


@receiver(setting_changed)
def reload_plugin_settings(*args, **kwargs) -> None:
    if kwargs["setting"] == "PLUGIN_CONFIGS":
        plugin_settings.reload()
