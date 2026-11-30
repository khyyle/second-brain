import SwiftUI
import XCTest
@testable import SecondBrainBar

@MainActor
final class FooterLayoutTests: XCTestCase {
    func testLongFilenameDoesNotMakeTheFooterTaller() async throws {
        func footerSize(filename: String) async throws -> CGSize {
            var snapshot = APIFixtures.desktop()
            snapshot["imports"] = [APIFixtures.importFile(path: "/drops/\(filename)", status: "processing")]
            let harness = try APITestHarness { _ in (200, snapshot) }
            let store = PipelineStore(config: harness.config, api: harness.client)
            await store.refreshNow()
            XCTAssertNotNil(store.parseDetail)
            let footer = ContentView(config: harness.config).footer
                .environmentObject(store)
                .padding(.horizontal, 14)
                .frame(width: Theme.Metric.popoverWidth)
            return NSHostingView(rootView: footer).fittingSize
        }

        let short = try await footerSize(filename: "Glow.pdf")
        let long = try await footerSize(filename: "Glow - Generative Flow with Invertible 1x1 Convolutions (Kingma & Dhariwal).pdf")
        XCTAssertEqual(long, short)
    }
}
