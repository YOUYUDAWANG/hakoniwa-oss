import AuthenticationServices
import Foundation
#if os(iOS)
import UIKit
#elseif os(macOS)
import AppKit
#endif

extension LifeClient {
    func loginOptions() async throws -> (id: String, challenge: Data) {
        let (data, _) = try await send("api/auth/login/options", method: "POST", body: Data("{}".utf8), owner: false, anonymous: true)
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = obj["challenge_id"] as? String,
              let options = obj["options"] as? [String: Any],
              let challengeText = options["challenge"] as? String,
              let challenge = Base64URL.decode(challengeText) else {
            throw LifeFailure.decode
        }
        return (id, challenge)
    }

    func login(challengeID: String, credential: [String: Any]) async throws {
        let body = try JSONSerialization.data(withJSONObject: ["challenge_id": challengeID, "credential": credential])
        let (_, response) = try await send("api/auth/login/verify", method: "POST", body: body, owner: false, anonymous: true)
        let fields = Dictionary(response.allHeaderFields.map { ("\($0.key)", "\($0.value)") }, uniquingKeysWith: { _, last in last })
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: fields, for: server)
        guard let token = cookies.first(where: { $0.name == "hk_session" })?.value, !token.isEmpty else {
            throw LifeFailure.noSession
        }
        await MainActor.run { self.sessionToken = token }
    }

    @MainActor
    func streamChat(_ path: String, method: String = "POST", json: Any? = nil, owner: Bool = true) -> AsyncThrowingStream<ChatSSEFrame, Error> {
        AsyncThrowingStream { continuation in
            let req: URLRequest
            do {
                let body = try json.map { try JSONSerialization.data(withJSONObject: $0) }
                req = try self.buildRequest(
                    path, method: method, body: body, owner: owner,
                    anonymous: false, accept: "text/event-stream",
                    contentType: body == nil ? nil : "application/json"
                )
            } catch {
                continuation.finish(throwing: error)
                return
            }
            let task = Task.detached { [session = self.session] in
                do {
                    let (bytes, response) = try await session.bytes(for: req)
                    let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                    guard (200..<300).contains(code) else {
                        var errBytes = Data()
                        for try await b in bytes.prefix(2048) { errBytes.append(b) }
                        throw LifeFailure.http(code, LifeDetail.message(code: code, body: errBytes))
                    }
                    var parser = SSEParser()
                    var lineBuffer = Data()
                    for try await byte in bytes {
                        if byte == 0x0A {
                            let line = String(decoding: lineBuffer, as: UTF8.self)
                            lineBuffer.removeAll(keepingCapacity: true)
                            if let ev = parser.consume(line), let frame = try ChatSSEDecoder.decode(ev) {
                                continuation.yield(frame)
                            }
                        } else if byte != 0x0D {
                            lineBuffer.append(byte)
                        }
                    }
                    if !lineBuffer.isEmpty {
                        _ = parser.consume(String(decoding: lineBuffer, as: UTF8.self))
                    }
                    if let ev = parser.consume(""), let frame = try ChatSSEDecoder.decode(ev) {
                        continuation.yield(frame)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

enum PasskeyLogin {
    @MainActor
    static func assert(relyingParty: String, challenge: Data) async throws -> [String: Any] {
        let signer = PasskeySigner()
        let assertion = try await signer.assert(relyingParty: relyingParty, challenge: challenge)
        return WebAuthnJSON.assertion(
            credentialID: assertion.credentialID,
            clientDataJSON: assertion.rawClientDataJSON,
            authenticatorData: assertion.rawAuthenticatorData,
            signature: assertion.signature,
            userHandle: assertion.userID
        )
    }
}

private final class PasskeySigner: NSObject, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding {
    private var continuation: CheckedContinuation<ASAuthorizationPlatformPublicKeyCredentialAssertion, Error>?
    private var controller: ASAuthorizationController?

    func assert(relyingParty: String, challenge: Data) async throws -> ASAuthorizationPlatformPublicKeyCredentialAssertion {
        try await withCheckedThrowingContinuation { continuation in
            self.continuation = continuation
            let provider = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: relyingParty)
            let request = provider.createCredentialAssertionRequest(challenge: challenge)
            request.userVerificationPreference = .required
            let controller = ASAuthorizationController(authorizationRequests: [request])
            controller.delegate = self
            controller.presentationContextProvider = self
            self.controller = controller
            controller.performRequests()
        }
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        guard let assertion = authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else {
            continuation?.resume(throwing: LifeFailure.decode)
            continuation = nil
            return
        }
        continuation?.resume(returning: assertion)
        continuation = nil
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        continuation?.resume(throwing: error)
        continuation = nil
    }

    func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        #if os(iOS)
        let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first { $0.activationState == .foregroundActive }
        return scene?.windows.first { $0.isKeyWindow } ?? scene?.windows.first ?? ASPresentationAnchor()
        #else
        return NSApplication.shared.keyWindow ?? NSApplication.shared.windows.first ?? NSWindow()
        #endif
    }
}
