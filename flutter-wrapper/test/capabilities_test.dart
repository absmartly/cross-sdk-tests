// Capability test: GET /capabilities reports every self-test result as it is.
// GET /capabilities must report each self-test's result as it is.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import '../lib/holdout_self_test.dart' as holdout;
import '../lib/switchback_self_test.dart' as switchback;
import '../server.dart' as server;

void main() {
  test('every self-test result is reported as it is', () async {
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
        expect(reported[capability], capability != failing, reason: '$capability while $failing fails');
      }
    }
  });
}
