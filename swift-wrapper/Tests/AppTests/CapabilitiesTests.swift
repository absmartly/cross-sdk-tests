// Capability test: GET /capabilities reports every self-test result as it is.
import Vapor
import XCTest
@testable import App

final class CapabilitiesTests: XCTestCase {
    // GET /capabilities must report each self-test's result as it is. A probe also fails with the one it depends on.
    func testCapabilitiesReportEverySelfTestResult() async throws {
        let app = try await Vapor.Application.make(.testing)
        try routes(app)
        let failsWith: [String: [String]] = ["holdouts": ["holdouts"], "holdout_arms": ["holdouts", "holdout_arms"], "switchback": ["switchback"], "integralFloatAttributes": ["switchback", "integralFloatAttributes"]]
        for failing in ["none"] + failsWith.keys {
            HoldoutSelfTest.holdoutsResult = failing != "holdouts"
            HoldoutSelfTest.holdoutArmsResult = failing != "holdout_arms"
            SwitchbackSelfTest.switchbackResult = failing != "switchback"
            SwitchbackSelfTest.integralFloatResult = failing != "integralFloatAttributes"
            let request = Vapor.Request(application: app, method: .GET, url: "/capabilities", on: app.eventLoopGroup.next())
            let response = try await app.responder.respond(to: request).get()
            let body = try XCTUnwrap(response.body.data)
            let reported = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
            for (capability, causes) in failsWith {
                XCTAssertEqual(reported[capability] as? Bool, !causes.contains(failing), "\(capability) while \(failing) fails")
            }
        }
        try await app.asyncShutdown()
    }

    override func tearDown() {
        HoldoutSelfTest.holdoutsResult = nil
        HoldoutSelfTest.holdoutArmsResult = nil
        SwitchbackSelfTest.switchbackResult = nil
        SwitchbackSelfTest.integralFloatResult = nil
    }
}
