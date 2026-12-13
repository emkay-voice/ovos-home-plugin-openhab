# <img src='https://raw.githubusercontent.com/emkay-voice/ovos-home-plugin-openhab/main/icon.png' card_color='#E64A19' width='50' height='50' style='vertical-align:bottom'/> ovos-home-plugin-openhab

[openHAB](https://www.openhab.org) as one brand of the one home for OpenVoiceOS, [ovos-PHAL-plugin-home](https://github.com/emkay-voice/ovos-PHAL-plugin-home): openHAB's lights, outlets, blinds, thermostats and sensors, with openHAB's own rooms and scenes.

Made for [Emkay](https://emkay.ai), and works on any OVOS with the home plugin.

**All in the house.** openHAB's own REST API, and its event stream (server-sent events) so changes come as they happen. openHAB is found on the network by mDNS – not through myopenHAB.

## One list, kept in openHAB

What comes along is what openHAB's **semantic model** says – the same model openHAB's own UI and voice add-ons use:

| openHAB | The home |
|---|---|
| Locations (rooms) | rooms, merged with other brands' rooms of the same name |
| Equipment | devices: a Lightbulb with a Switch and a Dimmer point is one lamp |
| Points | what a device can do and what it measures |
| `synonyms` metadata | other names for a room or a device |
| scenes (Settings → Scenes) | scenes |

Items that are not in the semantic model are left out. To add something, give it a place in the model in openHAB – there is no second list in the control panel.

| Item | The home |
|---|---|
| Switch | on/off |
| Dimmer | brightness (and on/off, unless the equipment has a Switch) |
| Color | colour and brightness |
| Dimmer or Number with the property ColorTemperature | warmth (0 % is cold, 100 % warm, as the Hue binding) |
| Rollershutter | position (openHAB's 0 = up is the home's 100 = open) |
| Number:Temperature, Setpoint point | the temperature to heat to |
| Number with Temperature, Humidity, Illuminance, Power, Energy, CO2 or Battery | readings |
| Contact | open/closed, with events |
| Switch with Smoke, Water or Presence/Motion | alarms and movement, with events |

**Never:** Lock, GarageDoor, Gate and AlarmSystem equipment – opening the house by voice is left to openHAB itself.

## Pairing

In the control panel's page **Home**, under Brands: **Find and pair**. There is nothing to press – the brand checks that openHAB answers and remembers where it is.

If openHAB isn't found, or only lets signed-in users in (Settings → API Security, *Allow Implicit User Role* off): make an API token under your profile in openHAB's UI, and on the page's form **Connect a brand** choose openHAB and fill in its address (`192.168.1.70` is enough – the port 8080 is added) and the token as the key. The token is kept in the house, never in `mycroft.conf`.

## Tested

Against a real openHAB 4.3 (in a container) with a small semantic model: the home, setting lights, colour, blinds and the thermostat, and events from the stream. The tests run on the items that openHAB gave (`tests/items.json`). Reports from real houses are very welcome in the issues.

## Questions and ideas

Ask, share an idea or show what you made in [Smart home](https://github.com/orgs/emkay-voice/discussions/categories/smart-home) in Emkay's discussions – reading needs no account. Something that doesn't work goes in this repo's [issues](https://github.com/emkay-voice/ovos-home-plugin-openhab/issues).

## License

Apache-2.0. Made by [emkay-voice](https://github.com/emkay-voice), maintained by Andreas Lorensen.

The openHAB logo belongs to the openHAB Foundation. It is shown only to say what this plugin works with, taken from [Home Assistant's brands](https://github.com/home-assistant/brands); this plugin is not made or endorsed by them.
