"""openHAB as a brand: items as a real openHAB 4.3 gives them (items.json), through the real manager."""
import asyncio
import copy
import json
import threading
import time
from pathlib import Path

import pytest
from ovos_bus_client.message import Message

from ovos_home_plugin_openhab import OpenHABBrand, address, build_home, commands, number
from ovos_phal_plugin_home import BrandStorage, HomePlugin

ITEMS = json.loads((Path(__file__).parent / "items.json").read_text())
SCENES = [{"uid": "aften", "name": "Aftenhygge", "tags": ["Scene"]}]


class FakeOpenHAB:
    def __init__(self, url, token=""):
        assert url == "http://192.168.1.70:8080"
        self.items_ = copy.deepcopy(ITEMS)
        self.sent, self.scenes_run = [], []
        self.queue: asyncio.Queue = None

    async def items(self):
        return self.items_

    async def scenes(self):
        return SCENES

    async def command(self, item, cmd):
        self.sent.append((item, cmd))

    async def run_scene(self, uid):
        self.scenes_run.append(uid)

    async def events(self):
        self.queue = asyncio.Queue()
        while True:
            yield await self.queue.get()

    async def close(self):
        pass


class Bus:
    def __init__(self):
        self.handlers, self.emitted, self.lock = {}, [], threading.Lock()

    def on(self, t, h):
        self.handlers.setdefault(t, []).append(h)

    def once(self, t, h):
        self.on(t, h)

    def remove(self, t, h):
        pass

    def emit(self, m):
        json.dumps(m.data)
        with self.lock:
            self.emitted.append(m)
        for h in list(self.handlers.get(m.msg_type, [])):
            h(m)

    def last(self, t):
        with self.lock:
            return next((m for m in reversed(self.emitted) if m.msg_type == t), None)


def ask(bus, t, data=None):
    bus.emit(Message(t, data or {}))
    return bus.last(t + ".response").data


def wait(check, seconds=3):
    end = time.time() + seconds
    while not check() and time.time() < end:
        time.sleep(0.02)
    return check()


@pytest.fixture
def home(tmp_path):
    bus = Bus()
    storage = BrandStorage(tmp_path, "openhab")
    storage.set("url", "http://192.168.1.70:8080")
    brand = OpenHABBrand({}, storage, client_factory=FakeOpenHAB)
    p = HomePlugin(bus=bus, config={"data_dir": str(tmp_path)}, brands={"openhab": brand})
    assert wait(lambda: p.status.get("openhab") == "ok" and brand.api.queue is not None)
    yield bus, brand, p
    p.shutdown()


def push(p, brand, item, value, old):
    ev = {"topic": f"openhab/items/{item}/statechanged", "type": "ItemStateChangedEvent",
          "payload": json.dumps({"type": "String", "value": value, "oldType": "String", "oldValue": old})}
    p.loop.call_soon_threadsafe(brand.api.queue.put_nowait, ev)


def test_numbers():
    assert number("20.5 °C") == 20.5 and number("68 °F") == 20.0
    assert number("1.2 kW") == 1200 and number("NULL") is None and number("45") == 45


def test_what_is_typed_as_the_address():
    assert address("192.168.1.70") == "http://192.168.1.70:8080"
    assert address("openhab.local:8081/") == "http://openhab.local:8081"
    assert address("https://oh.example") == "https://oh.example" and address("") == ""


def test_connected_on_the_page(tmp_path):
    storage = BrandStorage(tmp_path, "openhab")
    brand = OpenHABBrand({}, storage)
    assert not brand.paired and brand.settings == {"address": "url", "key": "token"}
    storage.set("url", "192.168.1.70")
    storage.set("token", "oh.emkay.x")
    assert brand.paired and brand.url == "http://192.168.1.70:8080" and brand.token == "oh.emkay.x"


def test_the_semantic_model():
    home, routes, fields = build_home(ITEMS, SCENES)
    d = {x.name: x for x in home.devices}
    # not in the model, and the lock, are left out
    assert set(d) == {"Loftlampe", "Lyskæde", "Rullegardin", "Termostat", "Vindue", "Røgalarm"}
    assert {r.name: r.aliases for r in home.rooms} == {"Stue": ["dagligstue"], "Køkken": []}
    loft = d["Loftlampe"]
    assert loft.kind == "light" and loft.room == "gStue" and loft.aliases == ["lampen over bordet"]
    assert set(loft.capabilities) == {"on_off", "brightness"} and loft.state == {"on": True, "brightness": 60}
    assert fields["gLoft"]["on"]["item"] == "Loft_Power"
    assert d["Lyskæde"].state == {"color": {"h": 240, "s": 100}, "brightness": 40, "on": True}
    assert d["Rullegardin"].kind == "blind" and d["Rullegardin"].state == {"position": 70}
    t = d["Termostat"]
    assert t.kind == "climate" and t.state == {"temperature": 20.5, "target_temperature": 21.0}
    assert d["Vindue"].capabilities == {"contact": {}} and d["Vindue"].state == {"open": False}
    assert d["Røgalarm"].state == {"smoke": False} and d["Røgalarm"].room == "gKitchen"
    assert [s.name for s in home.scenes] == ["Aftenhygge"]


def test_commands():
    home, routes, fields = build_home(ITEMS, [])
    loft = fields["gLoft"]
    assert commands(loft, {"on": True, "brightness": 30}, {}) == [("Loft_Dim", "30")]
    assert commands(loft, {"on": False}, {}) == [("Loft_Power", "OFF")]
    assert commands(loft, {"on": True}, {}) == [("Loft_Power", "ON")]
    strip = fields["Strip"]
    assert commands(strip, {"color": {"h": 0, "s": 100}}, {"on": True, "brightness": 40}) == [("Strip", "0,100,40")]
    assert commands(strip, {"color": {"h": 0, "s": 100}}, {"on": False, "brightness": 0}) == [("Strip", "0,100,100")]
    assert commands(fields["Blind"], {"position": 100}, {}) == [("Blind", "UP")]
    assert commands(fields["Blind"], {"position": 25}, {}) == [("Blind", "75")]
    assert commands(fields["gTermo"], {"target_temperature": 22.5}, {}) == [("Termo_Set", "22.5 °C")]


def test_through_the_manager(home):
    bus, brand, p = home
    got = ask(bus, "ovos.home.get")
    names = {d["name"]: d for d in got["devices"]}
    assert names["Loftlampe"]["id"] == "openhab:gLoft" and names["Loftlampe"]["room"] == "home:stue"
    r = ask(bus, "ovos.home.set", {"target": {"devices": ["openhab:gLoft"]}, "set": {"brightness": 20}})
    assert r["ok"] and wait(lambda: brand.api.sent[-1:] == [("Loft_Dim", "20")])
    assert ask(bus, "ovos.home.scene.activate", {"id": "openhab:aften"})["ok"]
    assert brand.api.scenes_run == ["aften"]


def test_events(home):
    bus, brand, p = home
    ask(bus, "ovos.home.get")
    push(p, brand, "Window", "OPEN", "CLOSED")
    assert wait(lambda: bus.last("ovos.home.event") is not None)
    ev = bus.last("ovos.home.event").data
    assert (ev["type"], ev["device"], ev["room"]) == ("contact.opened", "openhab:Window", "home:køkken")
    push(p, brand, "Smoke", "ON", "OFF")
    assert wait(lambda: bus.last("ovos.home.event").data["type"] == "smoke.detected")
    assert bus.last("ovos.home.event").data["severity"] == "alarm"
    # the Dimmer's own "on" doesn't speak for the lamp: its Switch does
    push(p, brand, "Loft_Dim", "0", "60")
    assert wait(lambda: ask(bus, "ovos.home.device.get", {"id": "openhab:gLoft"})["device"]["state"]["brightness"] == 0)
    assert ask(bus, "ovos.home.device.get", {"id": "openhab:gLoft"})["device"]["state"]["on"] is True
