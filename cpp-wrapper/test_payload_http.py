"""HTTP regressions for the running C++ wrapper.

The C++ CI lane runs the payload tests against the final container:
CPP_WRAPPER_URL=http://127.0.0.1:3000 python3 cpp-wrapper/test_payload_http.py -v
The image build runs only the switchback fallback tests (--fallback-only) when the SDK lacks switchback.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


class WrapperHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_url = os.environ.get("CPP_WRAPPER_URL", "http://127.0.0.1:3000").rstrip("/")
        for attempt in range(60):
            try:
                with urlopen(cls.base_url + "/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                pass
            if attempt == 59:
                raise RuntimeError(f"C++ wrapper did not become ready at {cls.base_url}")
            time.sleep(1)


class PayloadHTTPTests(WrapperHTTPTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        scenarios = json.loads((Path(__file__).resolve().parents[1] / "test_scenarios_complete.json").read_text())
        cls.payload = next(s["contextData"] for s in scenarios if s["name"].startswith("413 - "))
        null_experiment = next(e for e in cls.payload["experiments"] if e["name"] == "exp_sb_allow_null")
        if "switchbackClusterValues" not in null_experiment or null_experiment["switchbackClusterValues"] is not None:
            raise AssertionError("Scenario 413 must supply an explicit null allow-list")
        # Non-lexical order makes a switch to sorted JSON visible on either serving route.
        null_experiment["switchbackClusters"] = {"store_id": "zone_null", "customer_id": "zone_customer"}
        cls.payload_path = "/context_payload/http-regression-" + uuid4().hex
        request = Request(
            cls.base_url + cls.payload_path,
            data=json.dumps({"data": cls.payload}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(request, timeout=5) as response:
            if response.status != 200 or json.load(response) != {"success": True}:
                raise AssertionError("Payload PUT failed")

    def get_payload(self, suffix):
        with urlopen(self.base_url + self.payload_path + suffix, timeout=5) as response:
            self.assertEqual(response.status, 200)
            return json.load(response)

    def test_collector_retains_explicit_null(self):
        # Absent and null serve identically, so treatment assertions cannot catch this loss.
        served = self.get_payload("/context")
        experiment = next(e for e in served["experiments"] if e["name"] == "exp_sb_allow_null")
        self.assertIn("switchbackClusterValues", experiment)
        self.assertIsNone(experiment["switchbackClusterValues"])

    def test_both_get_routes_preserve_payload_and_cluster_order(self):
        for suffix in ("", "/context"):
            with self.subTest(route=self.payload_path + suffix):
                served = self.get_payload(suffix)
                self.assertEqual(served, self.payload)
                for expected, actual in zip(self.payload["experiments"], served["experiments"]):
                    self.assertEqual(list(actual["switchbackClusters"]), list(expected["switchbackClusters"]))


class UnsupportedSwitchbackHTTPTests(WrapperHTTPTests):
    def test_no_header_capabilities_stay_false(self):
        with urlopen(self.base_url + "/capabilities", timeout=5) as response:
            capabilities = json.load(response)
        self.assertIs(capabilities["switchback"], False)
        self.assertIs(capabilities["integralFloatAttributes"], False)

    def assert_unsupported(self, route, index):
        for body in (json.dumps({"clusterUnit": "u", index: "0", "seed": "0", "armCount": 2}), "{"):
            with self.subTest(body=body):
                request = Request(self.base_url + route, data=body.encode(),
                                  headers={"Content-Type": "application/json"}, method="POST")
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=5)
                with caught.exception as response:
                    self.assertEqual(response.code, 501)
                    self.assertEqual(response.headers.get_content_type(), "application/json")
                    envelope = json.load(response)
                self.assertEqual(set(envelope), {"error", "events"})
                self.assertIsInstance(envelope["error"], str)
                self.assertTrue(envelope["error"])
                self.assertEqual(envelope["events"], [])

    def test_assign_returns_structured_501(self):
        self.assert_unsupported("/switchback/assign", "periodIndex")

    def test_permutation_returns_structured_501(self):
        self.assert_unsupported("/switchback/permutation", "cycleIndex")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--server-binary")
    parser.add_argument("--fallback-only", action="store_true")
    args, unittest_args = parser.parse_known_args()
    server = None
    try:
        if args.server_binary:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            os.environ["CPP_WRAPPER_URL"] = f"http://127.0.0.1:{port}"
            server = subprocess.Popen([args.server_binary], env=dict(os.environ, PORT=str(port)))
        suite = unittest.TestSuite()
        loader = unittest.defaultTestLoader
        suite.addTests(loader.loadTestsFromTestCase(
            UnsupportedSwitchbackHTTPTests if args.fallback_only else PayloadHTTPTests))
        unittest.main(argv=[__file__, *unittest_args], defaultTest="suite")
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
