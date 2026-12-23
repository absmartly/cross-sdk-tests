// Copy of dart-wrapper/self_test_support.dart; only the SDK imports differ.
// Offline fakes shared by the holdout and switchback self-tests.
import 'package:absmartly_sdk/absmartly.dart';
import 'package:absmartly_sdk/http_client.dart' show Response;

class ExposureLog implements ContextEventLogger {
  final List<Exposure> exposures = [];

  @override
  void handleEvent(Context context, EventType type, dynamic data) {
    if (type == EventType.exposure && data is Exposure) {
      exposures.add(data);
    }
  }
}

class NoHttpClient implements HTTPClient {
  @override
  Future<Response> get(String url, Map<String, String>? query,
          Map<String, String>? headers) =>
      Future.error(UnsupportedError('self-test is offline'));

  @override
  Future<Response> post(String url, Map<String, String>? query,
          Map<String, String>? headers, List<int>? body) =>
      Future.error(UnsupportedError('self-test is offline'));

  @override
  Future<Response> put(String url, Map<String, String>? query,
          Map<String, String>? headers, List<int>? body) =>
      Future.error(UnsupportedError('self-test is offline'));

  @override
  void close() {}
}
