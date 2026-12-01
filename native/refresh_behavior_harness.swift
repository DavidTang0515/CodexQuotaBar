import AppKit
import Foundation

@main
struct RefreshBehaviorHarness {
    static func main() {
        var s = RefreshSchedule()
        let t = Date(timeIntervalSince1970: 1000)
        precondition(s.begin(t))
        precondition(!s.begin(t, force: true))
        s.finish(t, success: true)
        precondition(!s.due(t.addingTimeInterval(59)))
        precondition(s.due(t.addingTimeInterval(60)))
        s.visible = true
        precondition(!s.due(t.addingTimeInterval(14)))
        precondition(s.due(t.addingTimeInterval(15)))
        precondition(!s.begin(t.addingTimeInterval(10), demand: true))
        precondition(s.begin(t.addingTimeInterval(11), demand: true))
        var now = t.addingTimeInterval(11)
        for delay: TimeInterval in [30, 60, 120, 300, 300] {
            s.finish(now, success: false)
            precondition(s.retryAt == now.addingTimeInterval(delay))
            precondition(!s.begin(now.addingTimeInterval(delay - 1), demand: true))
            now = now.addingTimeInterval(delay)
            precondition(s.begin(now))
        }
        s.finish(now, success: true)
        precondition(s.failures == 0 && s.retryAt == nil)
        s.paused = true
        precondition(!s.begin(now.addingTimeInterval(1000)))
        s.paused = false
        precondition(s.begin(now.addingTimeInterval(1000), demand: true))
        // Ten-minute logical-clock comparisons (startup included, endpoint excluded).
        for visible in [false, true] {
            var schedule = RefreshSchedule(); schedule.visible = visible
            var count = 0
            for second in 0..<600 {
                let instant = t.addingTimeInterval(Double(second))
                if schedule.begin(instant) { count += 1; schedule.finish(instant, success: true) }
            }
            precondition(count == (visible ? 40 : 10))
            print("10min simulated: old=2 new=\(count) visible=\(visible); not a battery benchmark")
        }
        print("PASS timing policy: 60/15/10, single-flight, backoff, success reset, sleep")
        guard CommandLine.arguments.contains("--integration") || CommandLine.arguments.contains("--tracking") || CommandLine.arguments.contains("--soak") || CommandLine.arguments.contains("--wake") else { return }
        precondition(ProcessInfo.processInfo.environment["CODEX_QUOTA_BAR_SUPPORT_DIR"] != nil)
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.accessory)
        let valid = QuotaSnapshot(ok: true, updatedAt: ISO8601DateFormatter().string(from: Date()), source: "fixture", error: nil, plan: nil, currentQuotaLeft: 70, currentQuotaReset: nil, fiveHourLeft: 70, sevenDayLeft: 80, fiveHourReset: nil, sevenDayReset: nil)
        let failed = QuotaSnapshot(ok: false, updatedAt: nil, source: "fixture", error: "fixture", plan: nil, currentQuotaLeft: nil, currentQuotaReset: nil, fiveHourLeft: nil, sevenDayLeft: nil, fiveHourReset: nil, sevenDayReset: nil)
        let app = AppDelegate()
        if CommandLine.arguments.contains("--soak") { app.runResourceScenario(valid: valid, duration: 600, visible: CommandLine.arguments.contains("--visible")) }
        else if CommandLine.arguments.contains("--tracking") { app.verifyTrackingDelivery(valid: valid) }
        else if CommandLine.arguments.contains("--wake") { app.verifyWakeRecovery(valid: valid) }
        else { app.verifyRefreshIntegration(valid: valid, failed: failed) }
    }
}
