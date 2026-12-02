import CoreFoundation
import CryptoKit
import Darwin
import Foundation
import Virtualization

let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let iso = URL(fileURLWithPath: CommandLine.arguments[2])
let key = SymmetricKey(data: try Data(contentsOf: root.appendingPathComponent("key")))
let lane = CommandLine.arguments[3]
let paired = CommandLine.arguments.contains("--pair")
let ownerIndex = CommandLine.arguments.firstIndex(of: "--owner-session")
let ownerSession = ownerIndex.map { URL(fileURLWithPath: CommandLine.arguments[$0 + 1], isDirectory: true) }
let reopening = CommandLine.arguments.contains("--reopen")
let stateIndex = CommandLine.arguments.firstIndex(of: "--state-dir")

let peer = lane == "alpha" ? "beta" : "alpha"
let barrier = root.deletingLastPathComponent()
let peerKey = reopening ? SymmetricKey(data: try Data(contentsOf: root.appendingPathComponent("previous-key"))) : paired ? SymmetricKey(data: try Data(contentsOf: barrier.appendingPathComponent(peer + "/key"))) : key
let log = root.appendingPathComponent("console.log")
let config = VZVirtualMachineConfiguration()
let loader = VZLinuxBootLoader(kernelURL: root.appendingPathComponent("Image"))
loader.initialRamdiskURL = root.appendingPathComponent("initrd")
loader.commandLine = "boot=casper console=tty0 console=hvc0 systemd.show_status=1 systemd.mask=gdm.service ---"
config.bootLoader = loader
config.cpuCount = 2
config.memorySize = 4 * 1024 * 1024 * 1024
let media = try VZDiskImageStorageDeviceAttachment(url: iso, readOnly: true)
config.storageDevices = [VZUSBMassStorageDeviceConfiguration(attachment: media)]
config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
config.socketDevices = [VZVirtioSocketDeviceConfiguration()]
if let stateIndex {
    let stateURL = URL(fileURLWithPath: CommandLine.arguments[stateIndex + 1], isDirectory: true)
    let filesystem = VZVirtioFileSystemDeviceConfiguration(tag: "workspace-state")
    filesystem.share = VZSingleDirectoryShare(directory: VZSharedDirectory(url: stateURL, readOnly: reopening))
    config.directorySharingDevices = [filesystem]
}

let graphics = VZVirtioGraphicsDeviceConfiguration()
graphics.scanouts = [VZVirtioGraphicsScanoutConfiguration(widthInPixels: 1024, heightInPixels: 768)]
config.graphicsDevices = [graphics]
config.keyboards = [VZUSBKeyboardConfiguration()]
config.pointingDevices = [VZUSBScreenCoordinatePointingDeviceConfiguration()]
FileManager.default.createFile(atPath: log.path, contents: nil)
let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: try FileHandle(forWritingTo: log))
config.serialPorts = [serial]
try config.validate()
let machine = VZVirtualMachine(configuration: config)
var done = false
var synchronizeInput = paired && ownerSession == nil
struct ManualInput: Decodable {
    let x: Int
    let y: Int
    let text: String

    func matches(_ workspace: String) -> Bool {
        (0..<640).contains(x) && (0..<480).contains(y) && text == workspace + " private guest input"
    }
}
var manualInput: ManualInput?
var mixedStart: UInt64?
var beforeDigest = ""
var nextFrameCapture = DispatchTime.now()
var commands = reopening ? ["denial", "frame", "readback"] :
    ["denial", "frame", "task", "readback-before", "pre-api-input", "api-write", "readback-no-write",
     "pointer-down", "pointer-up", "key-down", "key-up", "readback", "frame"]
var lastInputTime: UInt64 = 0
struct HostHold: Encodable {
    let downAckNs: UInt64
    let releaseReadyNs: UInt64
}
struct HostHoldReceipt: Encodable {
    let workspace: String
    let holds: [String: HostHold]
}
var hostHolds: [String: HostHold] = [:]

func saveHostHolds() throws {
    let receipt = HostHoldReceipt(workspace: lane, holds: hostHolds)
    let path = (ownerSession ?? root).appendingPathComponent(lane + "-held-input.json")
    try JSONEncoder().encode(receipt).write(to: path, options: .atomic)
    try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: path.path)
}

func hex(_ input: some Sequence<UInt8>) -> String {
    input.map { String(format: "%02x", $0) }.joined()
}

func finish(_ code: Int32) {
    guard !done else { return }
    done = true
    func recordCompletion(_ status: Int32) {
        if let ownerSession, !reopening {
            let kind = status == 0 ? "saved" : "failed"
            do { try Data([1]).write(to: ownerSession.appendingPathComponent(lane + "-" + kind), options: .atomic) }
            catch { exit(4) }
        }
        exit(status)
    }
    if machine.canStop {
        machine.stop { error in
            print(error == nil ? "owned guest stopped" : "owned guest stop failed")
            recordCompletion(error == nil ? code : 4)
        }
    } else { recordCompletion(code == 0 ? 4 : code) }
}

func exchange(_ connection: VZVirtioSocketConnection, _ request: String) -> Data? {
    let fd = connection.fileDescriptor
    var timeout = timeval(tv_sec: 8, tv_usec: 0)
    guard setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size)) == 0 else { return nil }
    let wire = Array(request.utf8)
    guard wire.withUnsafeBytes({ Darwin.write(fd, $0.baseAddress, wire.count) }) == wire.count else { return nil }
    var buffer = [UInt8](repeating: 0, count: 8192)
    var received = Data()
    while received.count <= 350_000 {
        let bytes = Darwin.read(fd, &buffer, buffer.count)
        guard bytes > 0 else { return nil }
        if let end = buffer[..<bytes].firstIndex(of: 10) {
            received.append(contentsOf: buffer[..<end])
            return received
        }
        received.append(contentsOf: buffer[..<bytes])
    }
    return nil
}

func verify(_ data: Data, _ nonce: String) -> [String: Any]? {
    guard data.count > 65, data[64] == 58 else { return nil }
    let body = data.dropFirst(65)
    let claim = String(decoding: data.prefix(64), as: UTF8.self)
    guard claim == hex(HMAC<SHA256>.authenticationCode(for: body, using: key)),
          let record = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any],
          record["workspace"] as? String == lane, record["nonce"] as? String == nonce else { return nil }
    return record
}

func resumeAfterPeer(_ socket: VZVirtioSocketDevice, index: Int, held: String, downAck: UInt64, deadline: DispatchTime) {
    guard !done else { return }
    if FileManager.default.fileExists(atPath: barrier.appendingPathComponent(peer + "-" + held).path) {
        // Both senders have an authenticated down receipt. Neither issues an up
        // until at least 125 ms after seeing its peer's receipt.
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(125)) {
            guard !done else { return }
            let releaseReady = DispatchTime.now().uptimeNanoseconds
            hostHolds[held] = HostHold(downAckNs: downAck, releaseReadyNs: releaseReady)
            print("workspace=\(lane) both_\(held)_inputs_held_ms>=125")
            print("workspace=\(lane) host_held=\(held) down_ack_ns=\(downAck) release_ns=\(releaseReady)")
            probe(socket, index: index, attempts: 1)
        }
    } else if DispatchTime.now() >= deadline {
        print("Peer did not reach", held, "barrier")
        finish(3)
    } else {
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(25)) {
            resumeAfterPeer(socket, index: index, held: held, downAck: downAck, deadline: deadline)
        }
    }
}

func hasWriteReceipt(_ value: Any?, status: Int, code: String, writeApplied: Bool) -> Bool {
    guard let record = value as? [String: Any],
          record["status"] as? Int == status, record["code"] as? String == code,
          let applied = record["write_applied"] as? NSNumber,
          CFGetTypeID(applied) == CFBooleanGetTypeID() else { return false }
    return applied.boolValue == writeApplied
}

func pngFrame(_ value: Any?) -> Data? {
    guard let encoded = value as? String, let image = Data(base64Encoded: encoded),
          image.prefix(8) == Data([137,80,78,71,13,10,26,10]) else { return nil }
    return image
}

func refreshOwnerFrame(_ socket: VZVirtioSocketDevice, session: URL, deadline: DispatchTime) {
    let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    let prefix = "frame:" + nonce
    let signature = hex(HMAC<SHA256>.authenticationCode(for: Data(prefix.utf8), using: key))
    nextFrameCapture = .now() + 2
    socket.connect(toPort: 40770) { result in
        guard !done else { return }
        guard case let .success(connection) = result else {
            waitForOwner(socket, until: deadline)
            return
        }
        DispatchQueue.global().async {
            let received = exchange(connection, prefix + ":" + signature + "\n")
            DispatchQueue.main.async {
                guard !done else { return }
                if let received, let record = verify(received, nonce), let image = pngFrame(record["value"]) {
                    do { try image.write(to: session.appendingPathComponent(lane + "-live.png"), options: .atomic) }
                    catch { finish(3); return }
                }
                waitForOwner(socket, until: deadline)
            }
        }
    }
}

func waitForOwner(_ socket: VZVirtioSocketDevice, until deadline: DispatchTime) {
    guard !done, let ownerSession else { return }
    if FileManager.default.fileExists(atPath: ownerSession.appendingPathComponent("run-input").path) {
        synchronizeInput = true
        probe(socket, index: 2, attempts: 1)
    } else if FileManager.default.fileExists(atPath: ownerSession.appendingPathComponent("run-mixed").path) {
        mixedStart = DispatchTime.now().uptimeNanoseconds
        probe(socket, index: 2, attempts: 1)
    } else if let request = try? Data(contentsOf: ownerSession.appendingPathComponent("manual-pair.json")) {
        guard request.count <= 512,
              let choices = try? JSONDecoder().decode([String: ManualInput].self, from: request),
              Set(choices.keys) == Set([lane, peer]), let choice = choices[lane], let peerChoice = choices[peer],
              choice.matches(lane), peerChoice.matches(peer) else {
            print("Invalid paired owner fixture input"); finish(3); return
        }
        manualInput = choice
        synchronizeInput = true
        probe(socket, index: 2, attempts: 1)
    } else if FileManager.default.fileExists(atPath: ownerSession.appendingPathComponent("run-" + lane).path) {
        probe(socket, index: 2, attempts: 1)
    } else if let request = try? Data(contentsOf: ownerSession.appendingPathComponent("manual-" + lane + ".json")) {
        guard request.count <= 256, let choice = try? JSONDecoder().decode(ManualInput.self, from: request),
              choice.matches(lane) else {
            print("Invalid owner fixture input"); finish(3); return
        }
        manualInput = choice
        probe(socket, index: 2, attempts: 1)
    } else if DispatchTime.now() >= deadline {
        print("Owner input window expired")
        finish(3)
    } else if DispatchTime.now() >= nextFrameCapture {
        refreshOwnerFrame(socket, session: ownerSession, deadline: deadline)
    } else {
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(200)) {
            waitForOwner(socket, until: deadline)
        }
    }
}

func probe(_ socket: VZVirtioSocketDevice, index: Int, attempts: Int) {
    guard !done, attempts > 0 else { return }
    let verb = commands[index]
    let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    let wireVerb = switch verb {
    case "denial", "pre-api-input", "post-api-input": "pointer-down"
    case "api-write" where mixedStart != nil: "api-save"
    case "readback-before", "readback-no-write": "readback"
    default: verb
    }
    var prefix = wireVerb + ":" + nonce
    if (verb == "pre-api-input" || verb == "pointer-down"), let choice = manualInput {
        prefix += ":" + hex("\(choice.x),\(choice.y),\(choice.text)".utf8)
    }
    let signingKey = verb == "denial" ? peerKey : key
    let signature = hex(HMAC<SHA256>.authenticationCode(for: Data(prefix.utf8), using: signingKey))
    let request = verb == "denial" && !paired && !reopening ? "invalid\n" : prefix + ":" + signature + "\n"
    socket.connect(toPort: 40770) { result in
        guard case let .success(connection) = result else {
            if index == 0 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3) {
                    probe(socket, index: index, attempts: attempts - 1)
                }
            } else { print("Guest connection failed for", verb); finish(3) }
            return
        }
        DispatchQueue.global().async {
            let received = exchange(connection, request)
            DispatchQueue.main.async {
                guard !done else { return }
                guard let received else { print("Guest response unavailable for", verb); finish(3); return }
                if verb == "denial" {
                    guard received == Data("DENIED".utf8) else { finish(3); return }
                    print("workspace=\(lane) \(reopening ? "prior_session_input_denied" : "crossed_or_invalid_input_denied")=true")
                } else {
                    guard let record = verify(received, nonce) else { print("Wrong authenticated response for", verb); finish(3); return }
                    switch verb {
                    case "frame":
                        guard let image = pngFrame(record["value"]) else { finish(3); return }
                        let digest = hex(SHA256.hash(data: image))
                        let name = index == 1 ? "before" : "after"
                        guard (try? image.write(to: root.appendingPathComponent(name + ".png"))) != nil else { finish(3); return }
                        if let ownerSession {
                            let phase = reopening ? "reopened" : name
                            do { try image.write(to: ownerSession.appendingPathComponent(lane + "-" + phase + ".png"), options: .atomic) }
                            catch { finish(3); return }
                        }
                        print("Authenticated guest frame", name, "bytes:", image.count)
                        if index == 1 { beforeDigest = digest }
                        else { guard beforeDigest != digest else { print("Guest frame did not change"); finish(3); return } }
                    case "pointer-down", "pointer-up", "key-down", "key-up":
                        var value = record["value"]
                        if verb == "pointer-down", let choice = manualInput {
                            guard let event = value as? [String: Any], let point = event["point"] as? [Int],
                                  point == [choice.x, choice.y] else { finish(3); return }
                            value = event["timing"]
                            print("workspace=\(lane) owner_point_readback=\(point[0]),\(point[1])")
                        }
                        guard let timing = value as? [UInt64], timing.count == 2,
                              lastInputTime < timing[0], timing[0] < timing[1] else { finish(3); return }
                        lastInputTime = timing[1]
                        print("workspace=\(lane) guest_event=\(verb) start_ns=\(timing[0]) end_ns=\(timing[1])")
                    case "task":
                        guard let task = record["value"] as? [String: Any],
                              task["status"] as? Int == 200, task["operation"] as? String == "save-marker" else {
                            print("Guest API task unavailable"); finish(3); return
                        }
                    case "pre-api-input", "post-api-input":
                        guard hasWriteReceipt(record["value"], status: 403, code: "api_write_required", writeApplied: false) else {
                            print("Guest did not reject unneeded GUI input"); finish(3); return
                        }
                        if verb == "post-api-input", let ownerSession {
                            do { try Data([1]).write(to: ownerSession.appendingPathComponent(lane + "-api-saved"), options: .atomic) }
                            catch { finish(3); return }
                            print("workspace=\(lane) api_save_and_post_write_gui_denial_verified=true")
                        } else {
                            print("workspace=\(lane) authenticated_input_before_api_denied=true")
                        }
                    case "api-write":
                        if mixedStart != nil && lane == "alpha" {
                            guard hasWriteReceipt(record["value"], status: 200, code: "saved", writeApplied: true) else {
                                print("Guest API save was not confirmed"); finish(3); return
                            }
                            commands.replaceSubrange((index + 1)..., with: ["readback", "post-api-input", "frame"])
                        } else if !hasWriteReceipt(record["value"], status: 405, code: "gui_only", writeApplied: false) {
                            print("Guest API did not explicitly decline the write"); finish(3); return
                        }
                    case "readback-before", "readback-no-write":
                        guard record["value"] is NSNull else { print("Guest marker already existed"); finish(3); return }
                        if verb == "readback-no-write" {
                            print("workspace=\(lane) api_unsupported_no_write_verified=true")
                            if let ownerSession {
                                do { try Data([1]).write(to: ownerSession.appendingPathComponent(lane + "-api-verified"), options: .atomic) }
                                catch { finish(3); return }
                            }
                        }
                    default:
                        guard record["value"] as? String == lane + " private guest input" else {
                            print("Guest-owned file readback did not match"); finish(3); return
                        }
                        print("workspace=\(lane) exact_guest_owned_file_readback=true")
                    }
                }
                fflush(stdout)
                if index + 1 == commands.count {
                    if synchronizeInput {
                        do { try saveHostHolds() }
                        catch { print("Paired input hold receipt could not be retained for", lane) }
                    }
                    if let mixedStart {
                        print("workspace=\(lane) mixed_workflow start_ns=\(mixedStart) verified_ns=\(DispatchTime.now().uptimeNanoseconds)")
                    }
                    finish(0)
                } else if ownerSession != nil && !reopening && index == 1 {
                    waitForOwner(socket, until: .now() + 75)
                } else if synchronizeInput && (verb == "pointer-down" || verb == "key-down") {
                    let kind = verb == "pointer-down" ? "pointer" : "keyboard"
                    let downAck = DispatchTime.now().uptimeNanoseconds
                    do {
                        try Data([1]).write(to: barrier.appendingPathComponent(lane + "-" + kind), options: .atomic)
                    } catch { finish(3); return }
                    resumeAfterPeer(socket, index: index + 1, held: kind, downAck: downAck, deadline: .now() + 40)
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                        probe(socket, index: index + 1, attempts: 1)
                    }
                }
            }
        }
    }
}

machine.start { result in
    guard case .success = result, let socket = machine.socketDevices.first as? VZVirtioSocketDevice else {
        print("Guest or private socket could not start"); finish(2); return
    }
    print("workspace=\(lane) started; waiting for the owned graphical fixture")
    fflush(stdout)
    DispatchQueue.main.asyncAfter(deadline: .now() + 25) { probe(socket, index: 0, attempts: 34) }
}
DispatchQueue.main.asyncAfter(deadline: .now() + (ownerSession == nil ? 135 : 170)) {
    print("Timed out awaiting Alpha fixture")
    finish(3)
}
RunLoop.main.run()
