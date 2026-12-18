import XCTest
@testable import SecondBrainBar

final class PipelineStatusTests: XCTestCase {
    private func detail(kind: String = "build", status: String = "running", result: [String: Any] = [:],
                        progress: [String: Any] = [:]) throws -> JobDetail {
        let data = try JSONSerialization.data(withJSONObject: [
            "job": APIFixtures.job(kind: kind, status: status, result: result),
            "progress": ["current": 0, "total": 2].merging(progress) { $1 },
        ])
        return try JSONDecoder().decode(JobDetail.self, from: data)
    }

    func testABuildShowsWhatItHasSpentOrThatTheCostIsUnknown() throws {
        func footer(_ cost: Any) throws -> String {
            let status = PipelineStatus(try detail(progress: ["phase": "compile", "cost_usd": cost]))
            return status.footerDetail(at: status.startedAt.addingTimeInterval(5))
        }
        XCTAssertEqual(try footer(0.5), "Building 1/2 · 5s · $0.50")
        XCTAssertEqual(try footer(0), "Building 1/2 · 5s")
        XCTAssertEqual(try footer(NSNull()), "Building 1/2 · 5s · cost unknown")
    }

    func testElapsedTimeAdvancesWithoutAnotherBackendSnapshot() throws {
        let status = PipelineStatus(try detail())
        XCTAssertEqual(status.footerDetail(at: status.startedAt.addingTimeInterval(65)), "Building 1/2 · 1m 5s")
        XCTAssertEqual(status.footerDetail(at: status.startedAt.addingTimeInterval(66)), "Building 1/2 · 1m 6s")
    }

    func testBuildAndGroupingPreviewsShowQueuedOrElapsedTime() throws {
        let queued = PipelineStatus(try detail(status: "queued"))
        XCTAssertEqual(queued.footerDetail(at: queued.startedAt.addingTimeInterval(60)), "Build queued")
        let preview = PipelineStatus(try detail(kind: "preview", progress: ["phase": "grouping"]))
        XCTAssertEqual(preview.footerDetail(at: preview.startedAt.addingTimeInterval(7)), "Grouping 1/2 · 7s")
    }

    func testTerminalStatusOverridesAnEarlierSuccessfulResult() throws {
        for state in ["failed", "interrupted"] {
            let job = try detail(status: state, result: ["outcome": "ok"]).job
            XCTAssertEqual(job.buildRun.outcome, .failed)
            XCTAssertTrue(job.buildRun.needsAttention)
        }
        XCTAssertEqual(try detail(status: "cancelled", result: ["outcome": "ok"]).job.buildRun.outcome, .stopped)
        XCTAssertEqual(try detail(status: "succeeded", result: ["outcome": "capped"]).job.buildRun.outcome, .capped)
    }
}
