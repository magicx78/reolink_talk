from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_CHANNEL,
    CONF_REOLINK_ENTRY_IDS,
    CONF_USE_GENERAL_VOLUME,
    DEFAULT_CHANNEL,
    DEFAULT_USE_GENERAL_VOLUME,
    DOMAIN,
)

# Reload the entry when options change (HA >= 2025.8); older HA applies them
# after a restart, as before.
_OptionsFlow = getattr(config_entries, "OptionsFlowWithReload", config_entries.OptionsFlow)


class ReolinkTalkConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        # One-click setup: we don't ask for credentials; we piggyback on the official
        # Reolink integration config entries.
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return self.async_create_entry(title="Reolink Talk", data={})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        # HA >= 2024.11 provides OptionsFlow.config_entry itself; passing the
        # entry into __init__ / storing it manually is the deprecated pattern.
        return ReolinkTalkOptionsFlowHandler()


class ReolinkTalkOptionsFlowHandler(_OptionsFlow):
    async def async_step_init(self, user_input=None):
        hass = self.hass
        reolink_entries = hass.config_entries.async_entries("reolink")
        entry_map = {e.entry_id: e.title for e in reolink_entries}

        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_REOLINK_ENTRY_IDS,
                    default=self.config_entry.options.get(CONF_REOLINK_ENTRY_IDS, list(entry_map.keys())),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[selector.SelectOptionDict(value=eid, label=title) for eid, title in entry_map.items()],
                        multiple=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_CHANNEL,
                    default=self.config_entry.options.get(CONF_CHANNEL, DEFAULT_CHANNEL),
                ): vol.Coerce(int),
                vol.Optional(
                    CONF_USE_GENERAL_VOLUME,
                    default=self.config_entry.options.get(CONF_USE_GENERAL_VOLUME, DEFAULT_USE_GENERAL_VOLUME),
                ): selector.BooleanSelector(),
            }
        )

        return self.async_show_form(step_id="init", data_schema=schema)
