"""Keep independently packaged Dart/Flutter assertions in sync without build coupling."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
DART_IMPORT = "import 'package:absmartly_dart/absmartly_dart.dart';"
# absmartly.dart is the full flutter-sdk 3.x API; it hides Response, which the probes' HTTP stubs return.
FLUTTER_IMPORTS = [
    "import 'package:absmartly_sdk/absmartly.dart';",
    "import 'package:absmartly_sdk/http_client.dart' show Response;",
]


class ProbeParityTests(unittest.TestCase):
    def test_lane_probes_only_differ_in_import(self):
        # Each lane tests its own public SDK package; only the copy note and those imports may differ.
        for name in ("holdout_self_test.dart", "switchback_self_test.dart"):
            with self.subTest(probe=name):
                dart = (ROOT / "dart-wrapper" / name).read_text().splitlines()
                flutter = (ROOT / "flutter-wrapper" / "lib" / name).read_text().splitlines()
                self.assertEqual(dart.count(DART_IMPORT), 1)
                at = dart.index(DART_IMPORT)
                expected = [f"// Copy of dart-wrapper/{name}; only the SDK imports differ."]
                expected += dart[:at] + FLUTTER_IMPORTS + dart[at + 1:]
                self.assertEqual(flutter, expected)


if __name__ == "__main__":
    unittest.main()
