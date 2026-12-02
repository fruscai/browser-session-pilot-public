import AppKit
import CoreServices
import Foundation

// Read only UTM's documented VM properties. Address a running process so the
// probe cannot launch UTM, and suppress both consent prompts and interaction.
let utmBundleID = "com.utmapp.UTM"

func fourCC(_ value: String) -> OSType {
    return value.utf8.reduce(0) { ($0 << 8) | OSType($1) }
}

func specifier(_ type: OSType, within container: NSAppleEventDescriptor,
               form: OSType, data: NSAppleEventDescriptor) throws -> NSAppleEventDescriptor {
    let record = NSAppleEventDescriptor.record()
    record.setDescriptor(NSAppleEventDescriptor(typeCode: type), forKeyword: AEKeyword(keyAEDesiredClass))
    record.setDescriptor(container, forKeyword: AEKeyword(keyAEContainer))
    record.setDescriptor(NSAppleEventDescriptor(enumCode: form), forKeyword: AEKeyword(keyAEKeyForm))
    record.setDescriptor(data, forKeyword: AEKeyword(keyAEKeyData))
    guard let object = record.coerce(toDescriptorType: DescType(typeObjectSpecifier)) else {
        throw NSError(domain: NSOSStatusErrorDomain, code: Int(errAECoercionFail))
    }
    return object
}

func read(_ property: String, vmID: UUID,
          target: NSAppleEventDescriptor) throws -> NSAppleEventDescriptor {
    let vm = try specifier(fourCC("UTMv"), within: .null(), form: OSType(formUniqueID),
                       data: NSAppleEventDescriptor(string: vmID.uuidString))
    let key = try specifier(OSType(cProperty), within: vm, form: OSType(formPropertyID),
                        data: NSAppleEventDescriptor(typeCode: fourCC(property)))
    let event = NSAppleEventDescriptor(eventClass: AEEventClass(kAECoreSuite),
                                      eventID: AEEventID(kAEGetData), targetDescriptor: target,
                                      returnID: AEReturnID(kAutoGenerateReturnID),
                                      transactionID: AETransactionID(kAnyTransactionID))
    event.setParam(key, forKeyword: AEKeyword(keyDirectObject))
    let flags = NSAppleEventDescriptor.SendOptions(rawValue: UInt(kAEWaitReply | kAENeverInteract | kAEDoNotPromptForUserConsent))
    let reply = try event.sendEvent(options: flags, timeout: 0.5)
    if let code = reply.paramDescriptor(forKeyword: AEKeyword(keyErrorNumber))?.int32Value, code != 0 {
        throw NSError(domain: NSOSStatusErrorDomain, code: Int(code))
    }
    guard let value = reply.paramDescriptor(forKeyword: AEKeyword(keyDirectObject)) else {
        throw NSError(domain: NSOSStatusErrorDomain, code: Int(errAEDescNotFound))
    }
    return value
}

func query(_ ids: [UUID]) -> [String: Any] {
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: utmBundleID)
    guard apps.count == 1, let app = apps.first,
          app.bundleURL?.standardizedFileURL.path == "/Applications/UTM.app" else {
        return ["error": "expected_utm_app_not_running"]
    }
    let target = NSAppleEventDescriptor(processIdentifier: app.processIdentifier)
    guard let address = target.aeDesc else { return ["error": "utm_address_unavailable"] }
    let permission = AEDeterminePermissionToAutomateTarget(address,
                                                           AEEventClass(kAECoreSuite),
                                                           AEEventID(kAEGetData), false)
    guard permission == noErr else {
        return ["error": "apple_events_permission", "os_status": permission]
    }
    let states = [
        fourCC("StSa"): "stopped", fourCC("StSb"): "starting", fourCC("StSc"): "started",
        fourCC("StSd"): "pausing", fourCC("StSe"): "paused", fourCC("StSf"): "resuming",
        fourCC("StSg"): "stopping",
    ]
    let backends = [fourCC("QeMu"): "qemu", fourCC("ApPl"): "apple"]
    let guests: [[String: Any]] = ids.map { id in
        do {
            let status = try read("StUs", vmID: id, target: target).enumCodeValue
            let backend = try read("BaKe", vmID: id, target: target).enumCodeValue
            let path = try read("file", vmID: id, target: target).fileURLValue?.path
            guard let state = states[status], let engine = backends[backend], let file = path else {
                return ["vm_id": id.uuidString, "error": "unrecognized_reply"]
            }
            return ["vm_id": id.uuidString, "state": state, "backend": engine, "bundle": file]
        } catch {
            return ["vm_id": id.uuidString, "error": "property_read_failed"]
        }
    }
    return ["guests": guests]
}

let ids = CommandLine.arguments.dropFirst().compactMap(UUID.init(uuidString:))
guard !ids.isEmpty, ids.count <= 2, ids.count == CommandLine.arguments.count - 1,
      Set(ids).count == ids.count else {
    fputs("Usage: utm-inventory ALPHA_UUID [BETA_UUID]\n", stderr)
    exit(2)
}
let data = try JSONSerialization.data(withJSONObject: query(ids), options: [.sortedKeys])
print(String(decoding: data, as: UTF8.self))
