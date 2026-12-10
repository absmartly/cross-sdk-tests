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
                self.assertEqual(flutter[0], f"// Copy of dart-wrapper/{name}; only the SDK imports differ.")
                self.assertEqual(dart.count(DART_IMPORT), 1)
                self.assertNotIn(DART_IMPORT, flutter)
                at = flutter.index(FLUTTER_IMPORTS[0])
                self.assertEqual(flutter[at:at + len(FLUTTER_IMPORTS)], FLUTTER_IMPORTS)
                self.assertTrue(all(flutter.count(line) == 1 for line in FLUTTER_IMPORTS))
                self.assertEqual(flutter[1:at] + [DART_IMPORT] + flutter[at + len(FLUTTER_IMPORTS):], dart)


if __name__ == "__main__":
    unittest.main()
