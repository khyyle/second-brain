import SwiftUI
import XCTest
@testable import SecondBrainBar

@MainActor
final class FooterLayoutTests: XCTestCase {
    func testFooterFitsOneRowWithActiveImportsOrARestartButton() async throws {
        func footerSize(ingesting: Bool, updateReady: Bool = false) async throws -> CGSize {
            var snapshot = APIFixtures.desktop()
            if ingesting {
                snapshot["imports"] = [APIFixtures.importFile(path: "/drops/Glow - Generative Flow with Invertible 1x1 Convolutions.pdf", status: "processing")]
                snapshot["triage_status"] = ["current_source": "chatgpt/chat.md", "started_at": APIFixtures.timestamp, "error": NSNull()]
            }
            let harness = try APITestHarness { _ in (200, snapshot) }
            let store = PipelineStore(config: harness.config, api: harness.client)
            await store.refreshNow()
            XCTAssertTrue(store.hasState)
            let updates = UpdateController()
            if updateReady { updates.stage {} }
            let footer = ContentView(config: harness.config).footer
                .environmentObject(store)
                .environmentObject(updates)
                .padding(.horizontal, 14)
            XCTAssertLessThanOrEqual(NSHostingView(rootView: footer.fixedSize()).fittingSize.width,
                                     Theme.Metric.popoverWidth)
            return NSHostingView(rootView: footer.frame(width: Theme.Metric.popoverWidth)).fittingSize
        }

        let idle = try await footerSize(ingesting: false)
        let busy = try await footerSize(ingesting: true)
        XCTAssertEqual(busy, idle)
        let ready = try await footerSize(ingesting: false, updateReady: true)
        XCTAssertEqual(ready.width, idle.width)
        XCTAssertLessThanOrEqual(ready.height, 32) // Same hit area as the build's Stop button.
    }
}
