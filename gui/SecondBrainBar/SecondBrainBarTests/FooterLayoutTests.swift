import SwiftUI
import XCTest
@testable import SecondBrainBar

@MainActor
final class FooterLayoutTests: XCTestCase {
    func testConcurrentParseAndTriageDoNotAddFooterLines() async throws {
        func footerSize(ingesting: Bool) async throws -> CGSize {
            var snapshot = APIFixtures.desktop()
            if ingesting {
                snapshot["imports"] = [APIFixtures.importFile(path: "/drops/Glow - Generative Flow with Invertible 1x1 Convolutions.pdf", status: "processing")]
                snapshot["triage_status"] = ["current_source": "chatgpt/chat.md", "started_at": APIFixtures.timestamp, "error": NSNull()]
            }
            let harness = try APITestHarness { _ in (200, snapshot) }
            let store = PipelineStore(config: harness.config, api: harness.client)
            await store.refreshNow()
            XCTAssertTrue(store.hasState)
            let footer = ContentView(config: harness.config).footer
                .environmentObject(store)
                .padding(.horizontal, 14)
                .frame(width: Theme.Metric.popoverWidth)
            return NSHostingView(rootView: footer).fittingSize
        }

        let idle = try await footerSize(ingesting: false)
        let busy = try await footerSize(ingesting: true)
        XCTAssertEqual(busy, idle)
    }
}
