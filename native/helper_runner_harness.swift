import Foundation
import Darwin

@main
struct HelperRunnerHarness {
    static func main() throws {
        func run(_ code: String, timeout: Double = 2) -> Result<Data, HelperFailure> {
            HelperRunner().run(executable: "/usr/bin/python3", arguments: ["-c", code], environment: ["PATH": "/usr/bin:/bin"], timeout: timeout)
        }
        if case let .success(data) = run("import os;os.write(2,b'x'*1000000);os.write(1,b'ok')") {
            precondition(String(data: data, encoding: .utf8) == "ok")
        } else { preconditionFailure("stderr pipe must be drained") }
        if case .failure(.outputLimit) = run("import os;os.write(1,b'x'*3000000)") {} else { preconditionFailure("stdout cap") }
        let before = ProcessInfo.processInfo.systemUptime
        if case .failure(.timeout) = run("import time;time.sleep(10)", timeout: 0.1) {} else { preconditionFailure("timeout") }
        precondition(ProcessInfo.processInfo.systemUptime - before < 3)
        let runner = HelperRunner()
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.1) { runner.cancelAll() }
        if case .failure(.cancelled) = runner.run(executable: "/usr/bin/python3", arguments: ["-c", "import time;time.sleep(10)"], environment: [:], timeout: 2) {} else { preconditionFailure("cancel") }
        // Closed streams must not prevent the deadline from cancelling a live child.
        if case .failure(.timeout) = run("import os,time;os.close(1);os.close(2);time.sleep(10)", timeout: 0.1) {} else { preconditionFailure("closed pipes") }
        let folder = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("cqb-lock-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let first = AppInstanceLock(), second = AppInstanceLock()
        precondition(first.acquire(path: folder.appendingPathComponent("instance.lock").path))
        precondition(!second.acquire(path: folder.appendingPathComponent("instance.lock").path))
        print("PASS helper transport: stderr drain, output cap, timeout, cancellation, closed pipes, instance lock")
    }
}
