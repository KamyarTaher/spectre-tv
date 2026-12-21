import Foundation
import IOKit.pwr_mgt

final class PlaybackCoordinator {
    private var assertionID: IOPMAssertionID = 0
    private var holdingAssertion = false

    private(set) var isActive = false
    private(set) var isPlaying = false
    private(set) var title = ""
    private(set) var subtitle = ""

    var onStateChange: ((PlaybackCoordinator) -> Void)?

    func update(active: Bool, playing: Bool, title: String, subtitle: String) {
        self.isActive = active
        self.isPlaying = active && playing
        self.title = title
        self.subtitle = subtitle
        syncSleepAssertion()
        onStateChange?(self)
    }

    func reset() {
        update(active: false, playing: false, title: "", subtitle: "")
    }

    private func syncSleepAssertion() {
        if isPlaying && !holdingAssertion {
            let reason = (title.isEmpty ? "Spectre TV playback" : "Spectre TV: \(title)") as CFString
            let status = IOPMAssertionCreateWithName(
                kIOPMAssertionTypePreventUserIdleDisplaySleep as CFString,
                IOPMAssertionLevel(kIOPMAssertionLevelOn),
                reason,
                &assertionID
            )
            holdingAssertion = (status == kIOReturnSuccess)
        } else if !isPlaying && holdingAssertion {
            IOPMAssertionRelease(assertionID)
            assertionID = 0
            holdingAssertion = false
        }
    }

    deinit {
        if holdingAssertion {
            IOPMAssertionRelease(assertionID)
        }
    }
}
