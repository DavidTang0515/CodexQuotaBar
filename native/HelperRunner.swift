import Foundation
import Darwin

enum HelperFailure: Error { case launch, timeout, cancelled, outputLimit }

// A single bounded reader for both helpers. Called only from a background queue.
final class HelperRunner {
    static let shared = HelperRunner()
    private let lock = NSLock()
    private var active: [ObjectIdentifier: Process] = [:]
    private var stopping = false

    func cancelAll() {
        lock.lock()
        stopping = true
        let processes = Array(active.values)
        lock.unlock()
        for process in processes where process.isRunning { process.terminate() }
    }

    func run(executable: String, arguments: [String], environment: [String: String], timeout: TimeInterval) -> Result<Data, HelperFailure> {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        process.environment = environment
        let output = Pipe(), errors = Pipe()
        process.standardOutput = output
        process.standardError = errors
        lock.lock()
        guard !stopping else { lock.unlock(); return .failure(.cancelled) }
        do { try process.run() } catch { lock.unlock(); return .failure(.launch) }
        active[ObjectIdentifier(process)] = process
        lock.unlock()
        defer {
            lock.lock(); active.removeValue(forKey: ObjectIdentifier(process)); lock.unlock()
            try? output.fileHandleForReading.close()
            try? errors.fileHandleForReading.close()
        }
        let descriptors = [output.fileHandleForReading.fileDescriptor, errors.fileHandleForReading.fileDescriptor]
        for fd in descriptors { _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK) }
        let started = ProcessInfo.processInfo.systemUptime
        var result = Data(), total = 0
        var ended: Set<Int32> = []
        var failure: HelperFailure?
        var terminationAt: TimeInterval?
        var bytes = [UInt8](repeating: 0, count: 16384)
        while true {
            let now = ProcessInfo.processInfo.systemUptime
            lock.lock(); let cancelled = stopping; lock.unlock()
            if failure == nil {
                if cancelled { failure = .cancelled }
                else if now - started >= timeout { failure = .timeout }
            }
            if failure != nil && terminationAt == nil {
                terminationAt = now
                if process.isRunning { process.terminate() }
            }
            // Python's SIGTERM handler has time to reap its app-server process group.
            if let terminationAt, now - terminationAt >= 2 {
                if process.isRunning { kill(process.processIdentifier, SIGKILL) }
                return .failure(failure ?? .timeout)
            }
            for fd in descriptors where !ended.contains(fd) {
                for _ in 0..<16 {
                    let count = Darwin.read(fd, &bytes, bytes.count)
                    if count == 0 { ended.insert(fd); break }
                    if count < 0 { break }
                    total += count
                    if fd == descriptors[0] && failure == nil {
                        if result.count + count <= 2 * 1024 * 1024 { result.append(contentsOf: bytes.prefix(count)) }
                        else { failure = .outputLimit }
                    }
                    // stderr is drained but never surfaced or stored.
                    if total > 8 * 1024 * 1024 { failure = .outputLimit }
                }
            }
            if !process.isRunning && ended.count == descriptors.count {
                if let failure { return .failure(failure) }
                return .success(result)
            }
            var pollFDs = descriptors.filter { !ended.contains($0) }.map { pollfd(fd: $0, events: Int16(POLLIN), revents: 0) }
            _ = poll(&pollFDs, nfds_t(pollFDs.count), 25)
        }
    }
}

// Keep the descriptor open for the entire GUI lifetime; tests use isolated paths.
final class AppInstanceLock {
    private var descriptor: Int32 = -1
    func acquire(path: String) -> Bool {
        descriptor = open(path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard descriptor >= 0 else { return false }
        if flock(descriptor, LOCK_EX | LOCK_NB) != 0 {
            close(descriptor); descriptor = -1
            return false
        }
        return true
    }
    deinit { if descriptor >= 0 { close(descriptor) } }
}
