using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

// No test framework dependencies: dotnet run --project tests/ProbeTests.csproj
var sameShape = typeof(SwitchbackSelfTest).GetMethod("SameShape",
    BindingFlags.Static | BindingFlags.NonPublic, null, new[] { typeof(byte[]), typeof(byte[]) }, null)!;
bool Matches(JsonNode a, JsonNode b) => (bool)sameShape.Invoke(null,
    new object[] { Encoding.UTF8.GetBytes(a.ToJsonString()), Encoding.UTF8.GetBytes(b.ToJsonString()) })!;
void Require(bool condition, string label)
{
    if (!condition) throw new Exception(label);
}
var baseline = JsonNode.Parse("""
    {"publishedAt":123,"exposures":[{"id":514,"name":"baseline","exposedAt":123}]}
    """)!;
var changed = baseline.DeepClone();
changed["publishedAt"] = 456;
changed["exposures"]![0]!["exposedAt"] = 789;
Require(Matches(baseline, changed), "timestamp values may differ");
changed["exposures"]![0]!.AsObject().Remove("exposedAt");
Require(!Matches(baseline, changed), "missing serialized exposedAt must fail before normalization");
changed = baseline.DeepClone();
changed.AsObject().Remove("publishedAt");
Require(!Matches(baseline, changed), "missing serialized publishedAt must fail");
changed = baseline.DeepClone();
changed["publishedAt"] = "123";
Require(!Matches(baseline, changed), "timestamp scalar type must match");
changed = baseline.DeepClone();
changed["exposures"]![0]!["switchbackOnly"] = true;
Require(!Matches(baseline, changed), "extra nested field must fail");
Require(SwitchbackSelfTest.Run(), "linked SDK self-test");
// 3.0 keys no cluster while 3 serves variant 5; a reader that keys 3.0 like 3, or one that keys no
// number at all, fails.
JsonElement Token(string json) => JsonDocument.Parse(json).RootElement.Clone();
Require(SwitchbackSelfTest.CheckIntegralFloat(Token("3.0"), Token("3")), "integral float check");
Require(!SwitchbackSelfTest.CheckIntegralFloat(Token("3"), Token("3")), "float keyed like the integer");
Require(!SwitchbackSelfTest.CheckIntegralFloat(Token("3.0"), Token("3.0")), "integer as a float");
Require(SwitchbackSelfTest.RunIntegralFloat(), "linked SDK integral-float self-test");
// The probe itself passes on this SDK (above), so only the gate can make it false: a failing
// switchback battery must withhold integralFloatAttributes.
var batteryRuns = 0;
Require(!SwitchbackSelfTest.RunIntegralFloatAfter(() => { batteryRuns++; return false; }),
    "integral float advertised despite a failing switchback battery");
Require(batteryRuns == 1, "switchback battery not consulted");
// Capability test: GET /capabilities reports every self-test result as it is.
// GET /capabilities must report each self-test's result as it is: runs the wrapper's own Program.cs.
var results = new Dictionary<string, FieldInfo>
{
    ["holdouts"] = Cache(typeof(HoldoutSelfTest), "Holdouts"),
    ["holdout_arms"] = Cache(typeof(HoldoutSelfTest), "HoldoutArms"),
    ["switchback"] = Cache(typeof(SwitchbackSelfTest), "Result"),
    ["integralFloatAttributes"] = Cache(typeof(SwitchbackSelfTest), "IntegralFloatResult"),
};
FieldInfo Cache(Type selfTest, string name) => selfTest.GetField(name, BindingFlags.Static | BindingFlags.NonPublic)!;
const string address = "http://127.0.0.1:3999";
new Thread(() => typeof(SwitchbackSelfTest).Assembly.EntryPoint!.Invoke(null, new object[] { new[] { "--urls", address } }))
    { IsBackground = true }.Start();
using var http = new HttpClient();
for (var attempt = 0; ; attempt++)
{
    try { await http.GetStringAsync(address + "/health"); break; }
    catch (HttpRequestException) when (attempt < 100) { await Task.Delay(100); }
}
foreach (var failing in results.Keys.Prepend("none"))
{
    foreach (var (capability, cache) in results) cache.SetValue(null, new Lazy<bool>(() => capability != failing));
    var reported = JsonNode.Parse(await http.GetStringAsync(address + "/capabilities"))!;
    foreach (var capability in results.Keys)
        Require((bool?)reported[capability] == (capability != failing), $"{capability} is misreported while {failing} fails");
}
Console.WriteLine("All probe regressions passed");
Environment.Exit(0);
