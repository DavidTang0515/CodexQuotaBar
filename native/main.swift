import AppKit
import Foundation
import ServiceManagement

private enum LoginItemCommand {
    case status
    case enable
    case disable

    init?(argument: String) {
        switch argument {
        case "--login-item-status":
            self = .status
        case "--enable-login-item":
            self = .enable
        case "--disable-login-item":
            self = .disable
        default:
            return nil
        }
    }
}

private func statusName(_ status: SMAppService.Status) -> String {
    switch status {
    case .enabled:
        return "enabled"
    case .notRegistered:
        return "notRegistered"
    case .requiresApproval:
        return "requiresApproval"
    case .notFound:
        return "notFound"
    @unknown default:
        return "notFound"
    }
}

private func writeError(_ message: String) {
    let data = Data((message + "\n").utf8)
    try? FileHandle.standardError.write(contentsOf: data)
}

private func printStatus(_ status: SMAppService.Status) {
    print(statusName(status))
}

private func runLoginItemCommand(_ command: LoginItemCommand) -> Int32 {
    let service = SMAppService.mainApp
    let initialStatus = service.status

    switch command {
    case .status:
        printStatus(initialStatus)
        return 0

    case .enable:
        switch initialStatus {
        case .enabled:
            printStatus(initialStatus)
            return 0
        case .requiresApproval, .notFound:
            printStatus(initialStatus)
            return 1
        case .notRegistered:
            break
        @unknown default:
            printStatus(initialStatus)
            return 1
        }

        do {
            try service.register()
        } catch {
            let currentStatus = service.status
            printStatus(currentStatus)
            writeError("login-item enable failed: \(error)")
            return 1
        }

        let currentStatus = service.status
        printStatus(currentStatus)
        return currentStatus == .enabled ? 0 : 1

    case .disable:
        switch initialStatus {
        case .notRegistered:
            printStatus(initialStatus)
            return 0
        case .enabled, .requiresApproval:
            break
        case .notFound:
            printStatus(initialStatus)
            return 1
        @unknown default:
            printStatus(initialStatus)
            return 1
        }

        do {
            try service.unregister()
        } catch {
            let currentStatus = service.status
            printStatus(currentStatus)
            writeError("login-item disable failed: \(error)")
            return 1
        }

        let currentStatus = service.status
        printStatus(currentStatus)
        return currentStatus == .notRegistered ? 0 : 1
    }
}

if CommandLine.arguments.count == 2,
   let command = LoginItemCommand(argument: CommandLine.arguments[1]) {
    exit(runLoginItemCommand(command))
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
