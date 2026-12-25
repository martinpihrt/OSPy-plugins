"""Air/wind MCP contracts and HTTP responses without loading GPIO modules."""

import ast
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from threading import Lock
import types
import unittest

import test_mcp_server as base

ROOT = Path(__file__).resolve().parents[1] / "plugins"


def namespace(owner):
    package_name = "_mcp_measurement_" + owner
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT / owner)]
    sys.modules[package_name] = package
    tree = ast.parse((ROOT / owner / "__init__.py").read_text(encoding="utf-8"))
    names = {"mcp_status", "mcp_register"}
    if owner == "air_temp_humi":
        names |= {"record_dht_sample", "record_dht_error", "DS18B20_store_valid_values", "mcp_ds18b20"}
    if owner == "wind_monitor":
        names.add("record_mcp_sample")
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert {node.name for node in functions} == names
    ns = dict(
        __package__=package_name,
        health_lock=Lock(),
        time=types.SimpleNamespace(time=lambda: 1000),
        time_=types.SimpleNamespace(time=lambda: 1000),
    )
    exec(
        compile(
            ast.Module(body=functions, type_ignores=[]),
            str(ROOT / owner / "__init__.py"),
            "exec",
        ),
        ns,
    )
    if owner == "air_temp_humi":
        ns.update(
            plugin_options=dict(
                enabled=True,
                enable_dht=True,
                ds_enabled=True,
                ds0_enabled=True,
                label="Air",
                label_ds0="Tank",
            ),
            sender=types.SimpleNamespace(is_alive=lambda: True),
            dht_mcp_state=dict(
                temperature=0, humidity=42, last_sample=998, last_error=0
            ),
            DS18B20_LAST_VALID=[5.8, None, None, None, None, None],
            DS18B20_LAST_VALID_TS=[997, 0, 0, 0, 0, 0],
            DS18B20_value_is_valid=lambda value: value not in (None, -127),
        )
    else:
        ns.update(
            wind_options=dict(use_wind_monitor=True, source="pcf8583", use_kmh=False),
            wind_sender=types.SimpleNamespace(is_alive=lambda: True),
            health_state=dict(
                last_reading=998,
                last_error=0,
                last_rejected=0,
                fault_active=False,
                mcp_sample=dict(
                    source="pcf8583",
                    last_reading=998,
                    speed_mps=2.5,
                    maximum_mps=4,
                    maximum_at="2026-12-24 12:00:00",
                    trend="down",
                    measurement_seconds=10,
                    raw_pulses=15,
                    wind_force=None,
                ),
            ),
        )
    return ns


class AirMCPTests(unittest.TestCase):
    def test_zero_temperature_and_individual_ds_values_have_units_and_times(self):
        ns = namespace("air_temp_humi")
        result = ns["mcp_status"]()
        self.assertEqual(len(result["readings"]), 8)
        temp, humi, ds = result["readings"][:3]
        self.assertEqual((temp["value"], temp["unit"], temp["status"]), (0, "C", "ok"))
        self.assertEqual((humi["value"], humi["unit"]), (42, "%"))
        self.assertEqual((ds["id"], ds["name"], ds["value"]), ("ds-0", "Tank", 5.8))
        self.assertEqual(ds["last_sample_unix"], 997)
        self.assertTrue(ds["measured_at"].endswith("+00:00"))
        self.assertEqual(ds["age_seconds"], 3)
        self.assertEqual(result["readings"][3]["status"], "disabled")
        json.dumps(result, allow_nan=False)

    def test_dht_and_ds_freshness_are_independent(self):
        ns = namespace("air_temp_humi")
        ns["DS18B20_LAST_VALID_TS"][0] = 900
        ns["record_sensor_success"] = lambda: None
        result = ns["mcp_status"]()
        self.assertEqual(result["readings"][0]["status"], "ok")
        self.assertEqual(result["readings"][2]["status"], "stale")
        self.assertIsNone(result["readings"][2]["value"])
        self.assertEqual(result["readings"][2]["last_value"], 5.8)
        ns["DS18B20_LAST_VALID_TS"][0] = 999
        ns["record_dht_error"]()
        result = ns["mcp_status"]()
        self.assertEqual(result["readings"][0]["status"], "error")
        self.assertEqual(result["readings"][2]["status"], "ok")

    def test_unavailable_stopped_disabled_future_and_non_finite_samples(self):
        for case in (
            "no_sample",
            "stale",
            "future",
            "disabled",
            "stopped",
            "nan",
            "infinite",
            "probe_error",
        ):
            with self.subTest(case=case):
                ns = namespace("air_temp_humi")
                if case == "no_sample":
                    ns["DS18B20_LAST_VALID_TS"][0] = 0
                elif case == "stale":
                    ns["DS18B20_LAST_VALID_TS"][0] = 900
                elif case == "future":
                    ns["DS18B20_LAST_VALID_TS"][0] = 1001
                elif case == "disabled":
                    ns["plugin_options"]["enabled"] = False
                elif case == "stopped":
                    ns["sender"] = None
                else:
                    ns["DS18B20_LAST_VALID"][0] = {
                        "nan": float("nan"),
                        "infinite": float("inf"),
                        "probe_error": -127,
                    }[case]
                reading = ns["mcp_status"]()["readings"][2]
                self.assertIsNone(reading["value"])
                self.assertFalse(reading["measurement_valid"])
                json.dumps(reading, allow_nan=False)

    def test_actual_dht_and_ds_cache_publication(self):
        ns = namespace("air_temp_humi")
        ns["record_dht_sample"](-2.5, 0)
        self.assertEqual(ns["mcp_status"]()["readings"][1]["value"], 0)
        ns["DS18B20_store_valid_values"]([12, -127, 3, 4, 5, 6])
        self.assertEqual(ns["DS18B20_LAST_VALID_TS"][0], 1000)
        self.assertEqual(ns["DS18B20_LAST_VALID"][0], 12)
        self.assertEqual(ns["DS18B20_LAST_VALID_TS"][1], 0)


class WindMCPTests(unittest.TestCase):
    def test_speed_units_source_maximum_and_zero_wind(self):
        ns = namespace("wind_monitor")
        result = ns["mcp_status"]()
        self.assertEqual(
            (result["speed_mps"], result["speed_kmh"], result["unit"]), (2.5, 9, "m/s")
        )
        self.assertEqual(result["maximum_mps"], 4)
        self.assertEqual(result["raw_pulses"], 15)
        ns["wind_options"]["use_kmh"] = True
        self.assertEqual(ns["mcp_status"]()["value"], 9)
        sample = ns["health_state"]["mcp_sample"]
        sample.update(source="rs485", speed_mps=0, wind_force=0)
        ns["wind_options"]["source"] = "rs485"
        result = ns["mcp_status"]()
        self.assertEqual(result["value"], 0)
        self.assertEqual(result["wind_force"], 0)
        self.assertIsNone(result["raw_pulses"])
        json.dumps(result, allow_nan=False)

    def test_worker_publishes_the_complete_accepted_sample(self):
        ns = namespace("wind_monitor")
        ns["record_mcp_sample"](
            "rs485",
            dict(
                meter=1.5,
                max_meter=4,
                log_date_maxspeed="saved time",
                trend="up",
                last_elapsed=10,
                last_raw_pulses=0,
            ),
            dict(wind_force=3),
        )
        ns["wind_options"]["source"] = "rs485"
        result = ns["mcp_status"]()
        self.assertEqual(result["speed_mps"], 1.5)
        self.assertEqual(result["wind_force"], 3)
        self.assertEqual(result["last_sample_unix"], 998)
        self.assertEqual(result["trend"], "up")

    def test_failures_never_look_like_a_current_valid_measurement(self):
        for case in (
            "no_sample",
            "stale",
            "future",
            "error",
            "rejected",
            "fault",
            "stopped",
            "disabled",
            "changed_source",
            "nan",
            "negative",
            "overflow",
        ):
            with self.subTest(case=case):
                ns = namespace("wind_monitor")
                state = ns["health_state"]
                sample = state["mcp_sample"]
                if case == "no_sample":
                    state["mcp_sample"] = {}
                elif case == "stale":
                    sample["last_reading"] = 900
                elif case == "future":
                    sample["last_reading"] = 1001
                elif case == "error":
                    state["last_error"] = 999
                elif case == "rejected":
                    state["last_rejected"] = 999
                elif case == "fault":
                    state["fault_active"] = True
                elif case == "stopped":
                    ns["wind_sender"] = None
                elif case == "disabled":
                    ns["wind_options"]["use_wind_monitor"] = False
                elif case == "changed_source":
                    ns["wind_options"]["source"] = "rs485"
                elif case == "nan":
                    sample["speed_mps"] = float("nan")
                elif case == "negative":
                    sample["speed_mps"] = -1
                if case == "overflow":
                    sample["speed_mps"] = 1e308
                result = ns["mcp_status"]()
                self.assertFalse(result["measurement_valid"])
                self.assertIsNone(result["value"])
                self.assertIsNone(result["speed_mps"])
                json.dumps(result, allow_nan=False)


@unittest.skipUnless(base.HAVE_MCP, "Install MCP dependencies")
class PluginMCPHTTPTests(unittest.TestCase):
    setUp = base.HttpTests.setUp
    tearDown = base.HttpTests.tearDown

    def test_actual_registration_discovery_and_wire_responses(self):
        for owner in ("air_temp_humi", "wind_monitor"):
            ns = namespace(owner)

            def register(_owner=owner, **kwargs):
                self.assertEqual(kwargs["permission"], "read")
                self.tools.register(_owner, **kwargs)

            ns["mcp_register"](register)

        async def run():
            async with base.httpx.AsyncClient(
                headers={"Authorization": "Bearer " + self.token}
            ) as client:
                async with base.streamable_http_client(
                    self.url, http_client=client
                ) as (read, write, _):
                    async with base.ClientSession(read, write) as session:
                        await session.initialize()
                        names = {t.name for t in (await session.list_tools()).tools}
                        for name in ("air_temp_humi__status", "wind_monitor__status"):
                            self.assertIn(name, names)
                            response = await session.call_tool(name, {})
                            self.assertFalse(response.isError)
                            data = json.loads(response.content[0].text)
                            if name.startswith("air_"):
                                self.assertEqual(data["readings"][2]["value"], 5.8)
                            else:
                                self.assertEqual(data["speed_mps"], 2.5)
                        self.tools.unregister("air_temp_humi")
                        self.assertNotIn(
                            "air_temp_humi__status",
                            {t.name for t in (await session.list_tools()).tools},
                        )

        asyncio.run(run())
