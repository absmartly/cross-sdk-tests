"""Keep independently packaged Dart/Flutter assertions in sync without build coupling."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent
DART_IMPORT = "import 'package:absmartly_dart/absmartly_dart.dart';"
FLUTTER_IMPORT = "import 'package:absmartly_sdk/absmartly.dart';"
# absmartly.dart is the full flutter-sdk 3.x API; it hides Response, which the shared HTTP stub returns.
FLUTTER_IMPORTS = {
    "holdout_self_test.dart": [FLUTTER_IMPORT],
    "switchback_self_test.dart": [FLUTTER_IMPORT],
    "self_test_support.dart": [FLUTTER_IMPORT, "import 'package:absmartly_sdk/http_client.dart' show Response;"],
}
# The Dart lane cannot depend on these; a Dart probe line naming one is Flutter-only.
FLUTTER_PACKAGES = re.compile(r"package:(absmartly_sdk|flutter)/")


class ProbeParityTests(unittest.TestCase):
    def test_lane_probes_only_differ_in_import(self):
        # Each lane tests its own public SDK package; only the copy note and those imports may differ.
        for name, flutter_imports in FLUTTER_IMPORTS.items():
            with self.subTest(probe=name):
                # Split on "\n" only: splitlines() also breaks at characters Dart keeps inside a line.
                dart = (ROOT / "dart-wrapper" / name).read_text().split("\n")
                flutter = (ROOT / "flutter-wrapper" / "lib" / name).read_text().split("\n")
                self.assertEqual(dart.count(DART_IMPORT), 1)
                # Otherwise a Flutter-only import added to both copies would pass as copied Dart source.
                self.assertFalse([line for line in dart if FLUTTER_PACKAGES.search(line)])
                at = dart.index(DART_IMPORT)
                expected = [f"// Copy of dart-wrapper/{name}; only the SDK imports differ."]
                expected += dart[:at] + flutter_imports + dart[at + 1:]
                self.assertEqual(flutter, expected)


if __name__ == "__main__":
    unittest.main()
