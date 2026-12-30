// Give macOS a distinct responsible app for removable build-volume access.
// The listener never runs this app. launchd starts it for nonempty inboxes.
import Foundation

let home = FileManager.default.homeDirectoryForCurrentUser
let root = home.appendingPathComponent("Library/Application Support/Tart CI/Betas")
let config = try JSONSerialization.jsonObject(with: Data(contentsOf: root.appendingPathComponent("config.json"))) as! [String: Any]
let builds = URL(fileURLWithPath: config["volume"] as! String).appendingPathComponent("Builds")
do {
    _ = try FileManager.default.contentsOfDirectory(atPath: builds.path)
    if CommandLine.arguments.dropFirst().first == "--check-storage" {
        try Data("Storage available\n".utf8).write(to: root.appendingPathComponent("storage-check"), options: .atomic)
        exit(0)
    }
    let process = Process()
    process.currentDirectoryURL = root
    process.executableURL = root.appendingPathComponent("Tart CI Beta Publisher")
    process.environment = [
        "HOME": home.path,
        "PATH": "/opt/homebrew/bin:\(home.path)/.cargo/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "BUILDS_ROOT": builds.path,
        "GIT_TERMINAL_PROMPT": "0",
        "LANG": "en_US.UTF-8"
    ]
    try process.run()
    process.waitUntilExit()
    exit(process.terminationStatus)
} catch {
    try? Data("\(error)\n".utf8).write(to: root.appendingPathComponent("publisher-error"), options: .atomic)
    exit(1)
}
