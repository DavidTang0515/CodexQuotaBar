import AppKit
import Foundation

@main
struct StatisticsBehaviorHarness {
    static func main() {
        guard let root = ProcessInfo.processInfo.environment["CODEX_QUOTA_BAR_SUPPORT_DIR"] else {
            fatalError("Use an isolated support directory")
        }
        let now = Date()
        let formatter = ISO8601DateFormatter()
        let baseReset = now.addingTimeInterval(14400)
        func run(_ name: String, minutes: Int = 30, stale: Bool = false,
                 value: (Int) -> Int, reset: (Int) -> Date?) -> (fiveHour: TrendMetric, sevenDay: TrendMetric, projection: String) {
            setenv("CODEX_QUOTA_BAR_SUPPORT_DIR", root + "/" + name, 1)
            let store = QuotaHistoryStore()
            for i in 0...minutes {
                let date = now.addingTimeInterval(Double(i - minutes) * 60 - (stale ? 600 : 0))
                let stamp = reset(i).map { formatter.string(from: $0) }
                store.record(snapshot: QuotaSnapshot(ok: true, updatedAt: formatter.string(from: date), source: "fixture",
                    error: nil, plan: nil, currentQuotaLeft: value(i), currentQuotaReset: stamp,
                    fiveHourLeft: value(i), sevenDayLeft: value(i), fiveHourReset: stamp, sevenDayReset: stamp))
            }
            return store.trends(now: now)
        }
        let jitter = run("jitter", value: { 90 - $0 }, reset: { baseReset.addingTimeInterval(Double($0 % 2)) })
        precondition(jitter.fiveHour.status == "valid")
        precondition(abs((jitter.fiveHour.currentRate ?? -1) - 60) < 0.01)
        let quiet = run("quiet", value: { _ in 90 }, reset: { _ in baseReset })
        precondition(quiet.fiveHour.status == "quiet" && quiet.fiveHour.currentRate == 0)
        let stale = run("stale", stale: true, value: { 90 - $0 }, reset: { _ in baseReset })
        precondition(stale.fiveHour.status == "stale" && stale.fiveHour.currentRate == nil)
        precondition(stale.projection.contains("Waiting for update") || stale.projection.contains("等待更新"))
        let short = run("short", minutes: 5, value: { 90 - $0 }, reset: { _ in baseReset })
        precondition(short.fiveHour.status == "insufficient")
        let missing = run("missing-reset", value: { 90 - $0 }, reset: { _ in nil })
        precondition(missing.fiveHour.currentRate == nil)
        let reset = run("real-reset", value: { $0 < 15 ? 50 : 100 },
                        reset: { $0 < 15 ? baseReset : baseReset.addingTimeInterval(18000) })
        precondition(reset.fiveHour.currentRate == 0)
        let drift = run("drift", value: { 90 - $0 }, reset: { baseReset.addingTimeInterval(Double($0)) })
        precondition(drift.fiveHour.status == "insufficient", "Do not chain tolerance indefinitely")
        let seven = run("seven", minutes: 144, value: { 90 - $0 / 30 }, reset: { _ in baseReset })
        precondition(seven.sevenDay.status == "valid")
        print("PASS statistics: jitter, cycle reset, anchored drift, missing reset, quiet, stale, minimum coverage, 7d")
#if UI_TESTING
        _ = NSApplication.shared
        AppDelegate().verifyUsageReliability()
#endif
    }
}
