import AuthenticationServices
import Foundation
import XCTest
@testable import Yinqi

final class LoginFailureTests: XCTestCase {
    func testNonPasskeyStagesOnlyRecordDomainAndCode() throws {
        let error = NSError(domain: NSURLErrorDomain, code: -1009, userInfo: [
            NSLocalizedDescriptionKey: "private-challenge",
            NSLocalizedFailureReasonErrorKey: "private-session-cookie",
            "credential": "private-credential"
        ])

        for stage in [LoginStage.options, .verify, .keychain] {
            let failure = try XCTUnwrap(LoginFailure(stage: stage, error: error))
            let record = try json(failure)
            XCTAssertEqual(Set(record.keys), ["time", "event", "stage", "domain", "code"])
            XCTAssertEqual(record["event"] as? String, "loginError")
            XCTAssertEqual(record["stage"] as? String, stage.rawValue)
            XCTAssertEqual(record["domain"] as? String, NSURLErrorDomain)
            XCTAssertEqual(record["code"] as? Int, -1009)
        }
    }

    func testPasskeyRecordsOnlyTheTwoSystemMessages() throws {
        let domain = ASAuthorizationError.errorDomain
        let code = ASAuthorizationError.Code.failed.rawValue
        let error = NSError(domain: domain, code: code, userInfo: [
            NSLocalizedDescriptionKey: "Authorization failed",
            NSLocalizedFailureReasonErrorKey: "The app is not associated with the domain.",
            "challenge": "private-challenge",
            "cookie": "private-session-cookie",
            "credential": "private-credential"
        ])

        let failure = try XCTUnwrap(LoginFailure(stage: .passkey, error: error))
        let record = try json(failure)
        XCTAssertEqual(Set(record.keys), [
            "time", "event", "stage", "domain", "code", "localizedDescription", "localizedFailureReason"
        ])
        XCTAssertEqual(record["stage"] as? String, "passkey")
        XCTAssertEqual(record["domain"] as? String, domain)
        XCTAssertEqual(record["code"] as? Int, code)
        XCTAssertEqual(record["localizedDescription"] as? String, "Authorization failed")
        XCTAssertEqual(record["localizedFailureReason"] as? String, "The app is not associated with the domain.")
    }

    func testOnlySystemPasskeyCancellationIsIgnored() {
        let code = ASAuthorizationError.Code.canceled.rawValue
        let canceled = NSError(domain: ASAuthorizationError.errorDomain, code: code)
        XCTAssertNil(LoginFailure(stage: .passkey, error: canceled))
        XCTAssertNotNil(LoginFailure(stage: .options, error: canceled))
        XCTAssertNotNil(LoginFailure(stage: .passkey, error: NSError(domain: NSOSStatusErrorDomain, code: code)))
    }

    func testLoginFailureWritesOneJSONLine() throws {
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let file = directory.appending(component: "probe.jsonl")
        let failure = try XCTUnwrap(LoginFailure(stage: .keychain,
                                                error: NSError(domain: NSOSStatusErrorDomain, code: -50)))
        ProbeLog(directory: directory).appendLoginFailure(failure)

        let written = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            FileManager.default.fileExists(atPath: file.path)
        }, object: nil)
        wait(for: [written], timeout: 3)
        let line = try String(contentsOf: file, encoding: .utf8)
        XCTAssertTrue(line.hasSuffix("\n"))
        XCTAssertEqual(line.filter { $0 == "\n" }.count, 1)
        let record = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any])
        XCTAssertEqual(record["event"] as? String, "loginError")
        XCTAssertEqual(record["stage"] as? String, "keychain")
        XCTAssertEqual(record["domain"] as? String, NSOSStatusErrorDomain)
        XCTAssertEqual(record["code"] as? Int, -50)
    }

    private func json(_ failure: LoginFailure) throws -> [String: Any] {
        let data = try JSONEncoder().encode(failure)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }
}
