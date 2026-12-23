// Capability test: GET /capabilities reports every self-test result as it is.
// GET /capabilities must report each self-test's result as it is. Run with `dart run test_capabilities.dart`.
import 'dart:convert';
import 'dart:io';

import 'holdout_self_test.dart' as holdout;
import 'server.dart' as server;
import 'switchback_self_test.dart' as switchback;

Future<void> main() async {
  await server.startServer();
  const capabilities = ['holdouts', 'holdout_arms', 'switchback', 'integralFloatAttributes'];
  for (final failing in ['none', ...capabilities]) {
    Future<bool> result(String capability) => Future.value(capability != failing);
    holdout.holdoutsResult = result('holdouts');
    holdout.holdoutArmsResult = result('holdout_arms');
    switchback.switchbackResult = result('switchback');
    switchback.integralFloatResult = result('integralFloatAttributes');
    final request = await HttpClient().getUrl(Uri.parse('http://127.0.0.1:3000/capabilities'));
    final response = await request.close();
    final reported = jsonDecode(await response.transform(utf8.decoder).join()) as Map;
    for (final capability in capabilities) {
      if (reported[capability] != (capability != failing)) {
        throw StateError('$capability is misreported while $failing fails');
      }
    }
  }
  exit(0);
}
