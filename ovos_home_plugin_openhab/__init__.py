"""ovos-home-plugin-openhab: openHAB as one brand of the home.

openHAB becomes part of the one home (ovos-PHAL-plugin-home) with what its
semantic model says: Locations are rooms, Equipment are devices, and the
Points of an equipment are what it can do and what it measures. Items that
aren't in the semantic model are left out – that is the list, kept in openHAB.
The ``synonyms`` metadata (the one openHAB's voice add-ons use) becomes other
names, and the UI's scenes (rules tagged ``Scene``) become scenes.

It talks to openHAB's REST API and follows its event stream (server-sent
events), so changes come as they happen. openHAB is found on the network by
mDNS and paired with "Find and pair" on the control panel's page Home. If
openHAB only lets signed-in users in, its address and an API token (made under
your profile in openHAB's UI) go in the page's form "Connect a brand".

Locks, garage doors, gates and alarm systems are never part of the home.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import quote, urlparse

from ovos_phal_plugin_home import BrandError, BrandHome, Device, FoundHub, HomeBrand, Result, Room, Scene
from ovos_utils.log import LOG

#: equipment that opens the house – never part of the home
NEVER = ("Lock", "GarageDoor", "Gate", "AlarmSystem")
#: equipment class -> kind
KINDS = {"Lightbulb": "light", "LightStripe": "light", "LightSource": "light", "Lamp": "light",
         "PowerOutlet": "outlet", "WallSwitch": "switch", "Blinds": "blind", "WindowCovering": "blind",
         "HVAC": "climate", "Thermostat": "climate", "RadiatorControl": "climate",
         "Fan": "fan", "AirConditioner": "climate", "AirPurifier": "air_purifier"}
#: property of a Number item -> the state field
NUMBERS = {"Temperature": "temperature", "Humidity": "humidity", "Illuminance": "illuminance",
           "Light": "illuminance", "Power": "power", "Energy": "energy", "CO2": "co2", "Battery": "battery"}
#: Number:<dimension> -> the state field, when the item has no property
DIMENSIONS = {"Temperature": "temperature", "Power": "power", "Energy": "energy", "Illuminance": "illuminance"}
#: property of an alarm/status Switch or Contact -> (state field, events (on, off))
ALARMS = {"Smoke": ("smoke", ("smoke.detected", "smoke.cleared")),
          "Water": ("leak", ("leak.detected", "leak.cleared")),
          "Moisture": ("leak", ("leak.detected", "leak.cleared")),
          "Presence": ("motion", ("motion.detected", "motion.cleared")),
          "Motion": ("motion", ("motion.detected", "motion.cleared"))}
CONTACT_EVENTS = ("contact.opened", "contact.closed")
#: a colour temperature Dimmer: 0 % is the coldest, 100 % the warmest (as the Hue binding has it)
CT_COLD, CT_WARM = 6500, 2000
#: who answers for "on" when an equipment has several items that can
PRIORITY = {"Switch": 3, "Color": 2, "Dimmer": 1}


# ---- openHAB's items -> the contract (pure, tested on their own) --------------

def semantics(item: dict) -> tuple[str, dict]:
    sem = (item.get("metadata") or {}).get("semantics") or {}
    return sem.get("value") or "", sem.get("config") or {}


def number(state: Any) -> Optional[float]:
    """openHAB's '21.5 °C', '1.2 kW', '45 %' -> 21.5 / 1200 / 45, in the contract's units."""
    if state is None:
        return None
    text = str(state).strip()
    if text in ("NULL", "UNDEF", ""):
        return None
    head, _, unit = text.partition(" ")
    try:
        v = float(head)
    except ValueError:
        return None
    unit = unit.strip()
    if unit in ("°F", "℉"):
        v = (v - 32) * 5 / 9
    elif unit == "kW":
        v *= 1000
    elif unit == "Wh":
        v /= 1000
    elif unit == "MWh":
        v *= 1000
    elif unit == "mired" and v:
        v = 1_000_000 / v
    return round(v, 2)


def hsb(state: Any) -> Optional[tuple[float, float, float]]:
    try:
        h, s, b = (float(x) for x in str(state).split(","))
        return h, s, b
    except (TypeError, ValueError):
        return None


def item_role(item: dict) -> Optional[tuple[str, dict]]:
    """(state field, how) for one item, or None if it isn't something for the home.

    ``how`` says how its state is read and commanded: on, dimmer, color, ct
    (a 0–100 % Dimmer), ct_k (Kelvin), shutter, setpoint or read – and, for a
    sensor, which events it gives.
    """
    base, _, dim = (item.get("type") or "").partition(":")
    value, config = semantics(item)
    prop = (config.get("relatesTo") or "").replace("Property_", "").split("_")[-1]
    readonly = bool((item.get("stateDescription") or {}).get("readOnly"))
    point = value.split("_")[1] if value.startswith("Point_") else ""
    if base == "Switch":
        if prop in ALARMS:
            field, events = ALARMS[prop]
            return field, {"how": "read", "events": events}
        if readonly or point in ("Status", "Measurement", "Alarm"):
            return None
        return "on", {"how": "on"}
    if base == "Contact":
        field, events = ALARMS.get(prop, ("open", CONTACT_EVENTS))
        return field, {"how": "read", "events": events, "on_state": "OPEN"}
    if base == "Dimmer":
        if prop == "ColorTemperature":
            return "color_temp", {"how": "ct"}
        if prop == "Battery":
            return "battery", {"how": "read"}
        if readonly:
            return None
        return "brightness", {"how": "dimmer"}
    if base == "Color":
        return ("color", {"how": "color"}) if not readonly else None
    if base == "Rollershutter":
        return ("position", {"how": "shutter"}) if not readonly else None
    if base == "Number":
        if prop == "ColorTemperature":
            return "color_temp", {"how": "ct_k"}
        if point == "Setpoint" and (prop == "Temperature" or dim == "Temperature"):
            return "target_temperature", {"how": "setpoint", "unit": bool(dim)}
        field = NUMBERS.get(prop) or DIMENSIONS.get(dim)
        if field:
            return field, {"how": "read"}
    return None


def field_value(field: str, how: dict, state: Any) -> dict:
    """The contract's state fields that one item's state gives."""
    kind = how["how"]
    if state in (None, "NULL", "UNDEF"):
        return {}
    if kind == "on":
        return {"on": state == "ON"}
    if "events" in how:
        return {field: state == how.get("on_state", "ON")}
    if kind == "color":
        got = hsb(state)
        if not got:
            return {}
        h, s, b = got
        return {"color": {"h": round(h), "s": round(s)}, "brightness": int(round(b)), "on": b > 0}
    v = number(state)
    if v is None:
        return {}
    if kind == "dimmer":
        return {"brightness": int(round(v)), "on": v > 0}
    if kind == "ct":
        return {"color_temp": int(round(CT_COLD - (CT_COLD - CT_WARM) * v / 100))}
    if kind == "ct_k":
        return {"color_temp": int(round(v))}
    if kind == "shutter":     # openHAB: 0 is up (open), 100 is down (closed)
        return {"position": int(round(100 - v))}
    return {field: int(round(v)) if field == "battery" else v}


def _caps(fields: dict[str, dict], items: dict[str, dict]) -> dict[str, dict]:
    caps: dict[str, dict] = {}
    for field, ref in fields.items():
        if field == "on":
            caps["on_off"] = {}
        elif field == "open":
            caps["contact"] = {}
        elif field == "color_temp":
            caps["color_temp"] = {"min": CT_WARM, "max": CT_COLD}
        elif field == "target_temperature":
            sd = items[ref["item"]].get("stateDescription") or {}
            caps["target_temperature"] = {"min": number(sd.get("minimum")) or 5,
                                          "max": number(sd.get("maximum")) or 30,
                                          "step": number(sd.get("step")) or 0.5}
        else:
            caps[field] = {}
    if "brightness" in caps or "color" in caps:
        caps.setdefault("on_off", {})
    return caps


def _kind(equipment_class: str, caps: dict) -> str:
    for part in reversed(equipment_class.split("_")[1:]):
        if part in KINDS:
            return KINDS[part]
    if caps.keys() & {"brightness", "color", "color_temp"}:
        return "light"
    if "position" in caps:
        return "blind"
    if "target_temperature" in caps:
        return "climate"
    if "on_off" in caps:
        return "switch"
    return "sensor"


def _synonyms(item: dict) -> list[str]:
    syn = ((item.get("metadata") or {}).get("synonyms") or {}).get("value") or ""
    return [s.strip() for s in syn.split(",") if s.strip()]


def build_home(items: list[dict], scenes: list[dict]):
    """The home openHAB's semantic model describes.

    Returns (home, routes, fields): routes is item -> (device id, field, how),
    fields is device id -> field -> {"item", "how"} – the item that is set
    for that field.
    """
    by_name = {i["name"]: i for i in items}

    def location_of(name: Optional[str], seen=()) -> Optional[str]:
        item = by_name.get(name or "")
        if not item or name in seen:
            return None
        value, config = semantics(item)
        if value.startswith("Location"):
            return name
        if config.get("hasLocation"):
            return config["hasLocation"]
        return location_of(config.get("isPointOf") or config.get("isPartOf"), (*seen, name))

    def equipment_of(name: str) -> Optional[str]:
        """The outermost equipment an item belongs to (an equipment can be part of another)."""
        value, config = semantics(by_name[name])
        found = name if value.startswith("Equipment") else None
        parent = config.get("isPointOf") or (config.get("isPartOf") if found else None)
        seen = {name}
        while parent in by_name and parent not in seen:
            seen.add(parent)
            pv, pc = semantics(by_name[parent])
            if not pv.startswith("Equipment"):
                break
            found = parent
            parent = pc.get("isPartOf")
        return found

    routes: dict[str, tuple[str, str, dict]] = {}
    fields: dict[str, dict[str, dict]] = {}
    classes: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    for item in items:
        value, _ = semantics(item)
        if item.get("type") == "Group" or not value.startswith(("Point", "Equipment")):
            continue
        role = item_role(item)
        if not role:
            continue
        field, how = role
        eq = equipment_of(item["name"])
        eq_class = semantics(by_name[eq])[0] if eq else ""
        if any(n in eq_class for n in NEVER) or (field == "position" and "Door" in eq_class):
            continue
        did = eq or item["name"]
        classes[did] = eq_class
        members.setdefault(did, []).append(item["name"])
        routes[item["name"]] = (did, field, how)
        have = fields.setdefault(did, {}).get(field)
        if have is None or PRIORITY.get(item["type"], 0) > PRIORITY.get(by_name[have["item"]]["type"], 0):
            fields[did][field] = {"item": item["name"], "how": how}

    rooms: dict[str, Room] = {}
    devices = []
    for did, dev_fields in fields.items():
        state: dict[str, Any] = {}
        for field, ref in dev_fields.items():
            for k, v in field_value(field, ref["how"], by_name[ref["item"]].get("state")).items():
                if k == field:
                    state[k] = v
                elif k not in dev_fields:     # a Dimmer's "on", unless a Switch answers for it
                    state.setdefault(k, v)
        caps = _caps(dev_fields, by_name)
        loc = location_of(did)
        if loc in by_name and loc not in rooms:
            rooms[loc] = Room(loc, by_name[loc].get("label") or loc, _synonyms(by_name[loc]))
        top = by_name[did]
        aliases = list(dict.fromkeys(s for n in [did, *members[did]] for s in _synonyms(by_name[n])))
        devices.append(Device(did, top.get("label") or did, _kind(classes[did], caps), caps, state,
                              loc if loc in rooms else None, True, aliases))
    home = BrandHome(list(rooms.values()), devices,
                     [Scene(s["uid"], s.get("name") or s["uid"]) for s in scenes])
    return home, routes, fields


def commands(dev_fields: dict[str, dict], values: dict, current: dict) -> list[tuple[str, str]]:
    """(item, command) pairs for the contract's absolute values on one device."""
    out: list[tuple[str, str]] = []
    done: set[str] = set()
    color = dev_fields.get("color")
    if values.get("on") is False:
        ref = dev_fields.get("on") or dev_fields.get("brightness") or color
        return [(ref["item"], "OFF")] if ref else []
    if "color" in values and color:
        b = values.get("brightness") or (current.get("brightness") if current.get("on") else None) or 100
        c = values["color"]
        out.append((color["item"], f"{c['h']},{c['s']},{b}"))
        done |= {"brightness", "on"}
    if "brightness" in values and "brightness" not in done:
        ref = dev_fields.get("brightness")
        if ref:
            out.append((ref["item"], str(values["brightness"])))
            done |= {"brightness", "on"}
        elif color:
            c = current.get("color") or {"h": 0, "s": 0}
            out.append((color["item"], f"{c['h']},{c['s']},{values['brightness']}"))
            done |= {"brightness", "on"}
    if "color_temp" in values and dev_fields.get("color_temp"):
        ref, k = dev_fields["color_temp"], values["color_temp"]
        if ref["how"]["how"] == "ct":
            pct = round((CT_COLD - k) / (CT_COLD - CT_WARM) * 100)
            out.append((ref["item"], str(max(0, min(100, pct)))))
        else:
            out.append((ref["item"], f"{k} K"))
    if values.get("on") and "on" not in done:
        ref = dev_fields.get("on") or dev_fields.get("brightness") or color
        if ref:
            out.insert(0, (ref["item"], "ON"))
    if "position" in values and dev_fields.get("position"):
        p = values["position"]
        out.append((dev_fields["position"]["item"], "UP" if p == 100 else "DOWN" if p == 0 else str(100 - p)))
    if "target_temperature" in values and dev_fields.get("target_temperature"):
        ref, t = dev_fields["target_temperature"], values["target_temperature"]
        out.append((ref["item"], f"{t} °C" if ref["how"].get("unit") else str(t)))
    return out


def address(text: str) -> str:
    """What was typed – '192.168.1.70', 'openhab.local:8080/', a full URL – as openHAB's URL."""
    text = (text or "").strip().rstrip("/")
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    parsed = urlparse(text)
    if parsed.port is None and parsed.scheme == "http":
        text = text.replace(parsed.netloc, parsed.netloc + ":8080", 1)
    return text


# ---- talking to openHAB -----------------------------------------------------

class OpenHAB:
    """openHAB's REST API: items, scenes, commands and the event stream."""

    TOPICS = ("openhab/items/*/statechanged,openhab/items/*/added,"
              "openhab/items/*/removed,openhab/items/*/updated")

    def __init__(self, url: str, token: str = ""):
        self.url = url.rstrip("/")
        self.token = token
        self._session = None

    def _headers(self, **more) -> dict:
        return {**({"Authorization": f"Bearer {self.token}"} if self.token else {}), **more}

    async def _request(self, method: str, path: str, **kw):
        import aiohttp
        if self._session is None:
            self._session = aiohttp.ClientSession()
        headers = self._headers(**kw.pop("headers", {}))
        async with self._session.request(method, self.url + path, headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=15), **kw) as r:
            if r.status in (401, 403):
                raise BrandError("refused", "openHAB wants an API token (settings: token)")
            if r.status >= 400:
                raise BrandError("brand_error", f"openHAB answered {r.status} on {path}")
            if r.content_type == "application/json":
                return await r.json()
            return None

    async def items(self) -> list[dict]:
        return await self._request("GET", "/rest/items?recursive=false&metadata=semantics,synonyms")

    async def scenes(self) -> list[dict]:
        try:
            return await self._request("GET", "/rest/rules?tags=Scene&summary=true") or []
        except BrandError as e:
            if e.code == "refused":
                raise
            return []

    async def command(self, item: str, command: str) -> None:
        await self._request("POST", f"/rest/items/{quote(item)}", data=command.encode(),
                            headers={"Content-Type": "text/plain"})

    async def run_scene(self, uid: str) -> None:
        await self._request("POST", f"/rest/rules/{quote(uid)}/runnow", json={})

    async def events(self) -> AsyncIterator[dict]:
        """openHAB's events as they come: {"topic", "type", "payload"}."""
        import aiohttp
        if self._session is None:
            self._session = aiohttp.ClientSession()
        async with self._session.get(f"{self.url}/rest/events?topics={self.TOPICS}", headers=self._headers(),
                                     timeout=aiohttp.ClientTimeout(total=None, sock_read=None)) as r:
            if r.status >= 400:
                raise BrandError("brand_error", f"openHAB's event stream answered {r.status}")
            async for raw in r.content:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    try:
                        yield json.loads(line[5:].strip())
                    except ValueError:
                        continue

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


class OpenHABBrand(HomeBrand):
    name = "openhab"
    display_name = "openHAB"
    pairs = True
    settings = {"address": "url", "key": "token"}

    def __init__(self, config: Optional[dict] = None, storage=None,
                 client_factory: Optional[Callable[[str, str], Any]] = None):
        super().__init__(config, storage)
        self._factory = client_factory or OpenHAB
        self.api = None
        self.home = BrandHome()
        self.routes: dict[str, tuple[str, str, dict]] = {}
        self.fields: dict[str, dict[str, dict]] = {}
        self._reader: Optional[asyncio.Task] = None

    @property
    def url(self) -> str:
        return address(self.setting("url"))

    @property
    def token(self) -> str:
        return self.setting("token")

    @property
    def paired(self) -> bool:
        return bool(self.url)

    @property
    def hosts(self) -> list[str]:
        return [urlparse(self.url).hostname] if self.url else []

    # ---- finding and pairing --------------------------------------------------

    async def discover(self) -> list[FoundHub]:
        if self.config.get("url"):
            return [FoundHub(self.config["url"], "openHAB", urlparse(self.config["url"]).hostname or "", True)]
        return await asyncio.get_running_loop().run_in_executor(None, self._browse)

    def _browse(self, seconds: float = 3) -> list[FoundHub]:
        try:
            from zeroconf import ServiceBrowser, Zeroconf
        except ImportError:
            return []
        found: dict[str, FoundHub] = {}

        class Listener:
            def add_service(self, zc_, type_, name):
                info = zc_.get_service_info(type_, name, 2000)
                if not info or not info.parsed_addresses():
                    return
                host = info.parsed_addresses()[0]
                url = f"{'https' if 'ssl' in type_ else 'http'}://{host}:{info.port}"
                found.setdefault(url, FoundHub(url, "openHAB", host))

            def update_service(self, *a):
                pass

            def remove_service(self, *a):
                pass

        zc = Zeroconf()
        try:
            ServiceBrowser(zc, ["_openhab-server._tcp.local.", "_openhab-server-ssl._tcp.local."], Listener())
            time.sleep(seconds)
        finally:
            zc.close()
        # the same openHAB on http and https: http, which needs no certificate
        hosts: dict[str, FoundHub] = {}
        for hub in sorted(found.values(), key=lambda h: h.id.startswith("https")):
            hosts.setdefault(hub.host, hub)
        return [FoundHub(h.id, h.name, h.host, h.id == self.url) for h in hosts.values()]

    async def pair(self, hub_id: str, progress: Callable[[str], None]) -> None:
        """Nothing to press: check that openHAB answers, and remember where it is."""
        api = self._factory(hub_id, self.token)
        try:
            await api.items()
        finally:
            await api.close()
        if self.storage:
            self.storage.set("url", hub_id)

    async def unpair(self, hub_id: str) -> None:
        await self.stop()
        if self.storage:
            self.storage.delete("url")
            self.storage.delete("token")

    # ---- life cycle -------------------------------------------------------------

    async def start(self) -> None:
        if not self.paired:
            return
        self.api = self._factory(self.url, self.token)
        await self.api.items()      # fails here, not later, if openHAB isn't there or wants a token
        self._reader = asyncio.get_running_loop().create_task(self._follow())

    async def stop(self) -> None:
        if self._reader:
            self._reader.cancel()
            self._reader = None
        if self.api is not None:
            await self.api.close()
            self.api = None

    async def _follow(self) -> None:
        delay = 5
        while True:
            try:
                async for ev in self.api.events():
                    delay = 5
                    self.on_openhab_event(ev)
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                LOG.info(f"openhab brand: event stream lost: {e}")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)
            self.home_changed()     # what changed while away comes with the next get_home()

    # ---- the home -------------------------------------------------------------

    async def get_home(self) -> BrandHome:
        if self.api is None:
            raise BrandError("unavailable", "not connected to openHAB")
        items = await self.api.items()
        scenes = await self.api.scenes()
        self.home, self.routes, self.fields = build_home(items, scenes)
        return self.home

    def _device(self, did: str) -> Optional[Device]:
        return next((d for d in self.home.devices if d.id == did), None)

    def on_openhab_event(self, ev: dict) -> None:
        parts = (ev.get("topic") or "").split("/")
        if len(parts) < 4 or parts[1] != "items":
            return
        item, what = parts[2], parts[3]
        if what in ("added", "removed", "updated"):
            self.home_changed()
            return
        if what != "statechanged" or item not in self.routes:
            return
        try:
            payload = json.loads(ev.get("payload") or "{}")
        except ValueError:
            return
        new, old = payload.get("value"), payload.get("oldValue")
        did, field, how = self.routes[item]
        dev = self._device(did)
        if dev is None:
            return
        mine = self.fields.get(did, {})
        changed = {k: v for k, v in field_value(field, how, new).items()
                   if (k == field and mine.get(field, {}).get("item") == item or k not in mine)
                   and dev.state.get(k) != v}
        if changed:
            dev.state.update(changed)
            self.update(did, changed)
        events = how.get("events")
        if events and new != old and old not in (None, "NULL", "UNDEF") and new not in ("NULL", "UNDEF"):
            self.event(events[0] if new == how.get("on_state", "ON") else events[1], did)
        if field == "battery":
            v, was = number(new), number(old)
            if v is not None and v <= 10 and (was is None or was > 10):
                self.event("battery.low", did, {"battery": int(v)})

    async def set(self, changes, transition_ms=None):
        results = []
        for did, values in changes.items():
            dev = self._device(did)
            if dev is None or did not in self.fields:
                results.append(Result(did, False, "unknown_device"))
                continue
            cmds = commands(self.fields[did], values, dev.state)
            if not cmds:
                results.append(Result(did, False, "not_supported"))
                continue
            try:
                for item, cmd in cmds:
                    await self.api.command(item, cmd)
                results.append(Result(did))
            except BrandError as e:
                results.append(Result(did, False, e.code))
            except Exception as e:  # noqa: BLE001
                LOG.error(f"openhab brand: {did}: {e}")
                results.append(Result(did, False, "unavailable"))
        return results

    async def activate_scene(self, scene_id: str) -> Result:
        try:
            await self.api.run_scene(scene_id)
            return Result(scene_id)
        except Exception:  # noqa: BLE001
            return Result(scene_id, False, "brand_error")
