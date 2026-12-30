import XCTest
@testable import SecondBrainBar

@MainActor
final class UpdateControllerTests: XCTestCase {
    func testRestartIsAvailableOnlyOncePerTerminationAttempt() async {
        let updates = UpdateController()
        XCTAssertEqual(updates.phase, .idle)
        XCTAssertFalse(updates.requiresSafeQuit)
        updates.restart()
        XCTAssertEqual(updates.phase, .idle)

        var attempts = 0
        updates.stage { attempts += 1 }
        XCTAssertTrue(updates.requiresSafeQuit)
        XCTAssertEqual(updates.phase, .ready)
        XCTAssertEqual(attempts, 0)
        updates.restart()
        updates.restart()
        XCTAssertEqual(attempts, 1)
        XCTAssertEqual(updates.phase, .restarting)

        updates.installationDeferred()
        XCTAssertEqual(updates.phase, .ready)
        updates.restart()
        XCTAssertEqual(attempts, 2)
    }

    func testFinishedCycleRetiresTheHandlerButStillProtectsQuit() async {
        let updates = UpdateController()
        updates.stage { XCTFail("This handler belongs to a completed Sparkle cycle") }
        XCTAssertTrue(updates.showsRestart)
        updates.finishCycle(failed: false)
        updates.finishCycle(failed: true)
        updates.installationDeferred()
        XCTAssertTrue(updates.requiresSafeQuit)
        XCTAssertFalse(updates.showsRestart)
        updates.restart()
    }
}
