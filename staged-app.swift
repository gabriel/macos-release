import AppKit
import Darwin

// Invoked by debug_app.py. The two-argument form quits only dist/<name>.app.
let arguments = CommandLine.arguments
guard arguments.count == 3 || (arguments.count == 7 && arguments[6] == "quit") ||
        (arguments.count == 8 && arguments[6] == "open") ||
        (arguments.count == 9 && arguments[6] == "smoke") ||
        (arguments.count >= 9 && arguments[6] == "test") else {
    exit(EX_USAGE)
}
let bundle = URL(filePath: arguments[1], directoryHint: .isDirectory)
let name = bundle.deletingPathExtension().lastPathComponent
let bundleID = arguments[2]
let prefix = arguments.count > 3 ? arguments[3] : ""
let dataKey = arguments.count > 3 ? arguments[4] : ""
let owner = arguments.count > 3 ? arguments[5] : nil
let action = arguments.count > 3 ? arguments[6] : "quit"
let files = FileManager.default

struct Failure: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

func processExists(_ pid: pid_t) -> Bool {
    guard pid > 0 else { return false }
    if Darwin.kill(pid, 0) == 0 { return true }
    return errno != ESRCH
}

@MainActor func runningApps() -> [NSRunningApplication] {
    NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
        .filter { !$0.isTerminated }
}

@MainActor func isTestHost(_ app: NSRunningApplication) -> Bool {
    guard let url = app.bundleURL else { return false }
    let plugins = url.appending(path: "Contents/PlugIns")
    return (try? files.contentsOfDirectory(atPath: plugins.path))?.contains { $0.hasSuffix(".xctest") } == true
}

@MainActor func quit(_ app: NSRunningApplication) throws {
    // The app may finish its smoke launch and exit on its own before we send
    // the quit request. AppKit can cache isTerminated, so verify the captured
    // process ID directly and only treat ESRCH for this process as a stop.
    let pid = app.processIdentifier
    if processExists(pid), !app.terminate(), processExists(pid) {
        throw Failure("\(name) declined to quit.")
    }
    let deadline = Date().addingTimeInterval(20)
    while processExists(pid), Date() < deadline {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    }
    guard !processExists(pid) else { throw Failure("The staged \(name) is still running.") }
}

@MainActor func prepare() throws {
    var running = runningApps()
    // Xcode and older checkouts can already be testing outside our lock.
    // Give a hosted run time to finish without closing anyone's interactive app.
    if action != "quit", !running.isEmpty, running.allSatisfy(isTestHost) {
        FileHandle.standardError.write(Data("Waiting for an existing \(name) test run to finish…\n".utf8))
        let deadline = Date().addingTimeInterval(120)
        repeat {
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
            running = runningApps()
        } while !running.isEmpty && running.allSatisfy(isTestHost) && Date() < deadline
    }
    guard !running.isEmpty else { return }
    let dataID = Bundle(url: bundle)?.object(forInfoDictionaryKey: dataKey) as? String
    let ours = running.filter {
        $0.bundleURL?.resolvingSymlinksInPath() == bundle.resolvingSymlinksInPath() &&
            (owner == nil || dataID == owner)
    }
    if action == "test" || (action != "quit" && ours.count != running.count) {
        let location = running.first?.bundleURL.map { " at " + $0.path } ?? ""
        throw Failure("\(name) Debug is running\(location). Wait for tests to finish or quit it before continuing.")
    }
    for app in ours { try quit(app) }
}

@MainActor func run() async throws -> Int32 {
    let parent = bundle.deletingLastPathComponent()
    // Opening with O_EXLOCK waits for other checkouts. Keep the file in place
    // so every contender locks the same inode, including during XCTest.
    var lock: Int32 = -1
    if owner != nil {
        try files.createDirectory(at: parent, withIntermediateDirectories: true)
        lock = open(parent.appending(path: "session.lock").path, O_CREAT | O_RDWR | O_EXLOCK | O_CLOEXEC, 0o600)
        guard lock >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
    }
    defer { if lock >= 0 { close(lock) } }
    if action == "quit" {
        try prepare()
        return 0
    }

    let source = URL(filePath: arguments[7], directoryHint: .isDirectory)
    guard Bundle(url: source)?.bundleIdentifier == bundleID else {
        throw Failure("Expected \(bundleID) at \(source.path).")
    }
    if action != "test", Bundle(url: source)?.object(forInfoDictionaryKey: dataKey) as? String != owner {
        throw Failure("Expected this checkout’s \(dataKey) in \(source.path).")
    }
    let hadApp = files.fileExists(atPath: bundle.path)
    if hadApp, Bundle(url: bundle)?.bundleIdentifier != bundleID {
        throw Failure("Refusing to replace an unrelated app at \(bundle.path).")
    }
    let stage = parent.appending(path: ".stage-\(UUID().uuidString)", directoryHint: .isDirectory)
    try files.createDirectory(at: stage, withIntermediateDirectories: false)
    let copy = stage.appending(path: bundle.lastPathComponent, directoryHint: .isDirectory)
    var keepBackup = false
    defer { if !keepBackup { try? files.removeItem(at: stage) } }
    try files.copyItem(at: source, to: copy)
    try prepare()

    // Swap on the same volume. Never merge test plug-ins into the interactive app.
    func swap() throws {
        guard renamex_np(copy.path, bundle.path, UInt32(RENAME_SWAP)) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
    }
    if hadApp { try swap() }
    else { try files.moveItem(at: copy, to: bundle) }

    if action == "test" {
        let test = Process()
        test.executableURL = URL(filePath: "/usr/bin/env")
        test.arguments = Array(arguments.dropFirst(8))
        let result = Result {
            try test.run()
            test.waitUntilExit()
            return test.terminationStatus
        }
        if hadApp {
            do { try swap() } catch {
                keepBackup = true
                throw Failure("Couldn’t restore \(name) Debug. The previous app is at \(copy.path).")
            }
        } else {
            try files.removeItem(at: bundle)
        }
        return try result.get()
    }

    let config = NSWorkspace.OpenConfiguration()
    let data = stage.appending(path: "Data", directoryHint: .isDirectory)
    if action == "smoke" {
        // Start the ordinary app with fresh data before swapping in the XCTest host.
        let models = stage.appending(path: "Models", directoryHint: .isDirectory)
        for directory in [data, models] {
            try files.createDirectory(at: directory, withIntermediateDirectories: false)
        }
        config.environment = ["\(prefix)_DATA_DIR": data.path, "\(prefix)_MODELS_DIR": models.path]
    } else {
        config.environment = ProcessInfo.processInfo.environment.filter {
            ["\(prefix)_DATA_DIR", "\(prefix)_MODELS_DIR"].contains($0.key) && !$0.value.isEmpty
        }
    }
    // Wait for Launch Services to register this instance before releasing the lock.
    let app = try await NSWorkspace.shared.openApplication(at: bundle, configuration: config)
    guard app.bundleURL?.resolvingSymlinksInPath() == bundle.resolvingSymlinksInPath(),
          app.bundleIdentifier == bundleID else {
        throw Failure("Launch Services opened a different copy of \(name).")
    }
    print("Opened \(bundle.path)")
    if action == "smoke" {
        let pid = app.processIdentifier
        let readyFile = arguments[8]
        func ready() -> Bool {
            app.isFinishedLaunching && (readyFile.isEmpty || files.fileExists(atPath: data.appending(path: readyFile).path))
        }
        let deadline = Date().addingTimeInterval(30)
        while processExists(pid), !ready(), Date() < deadline {
            try await Task.sleep(for: .milliseconds(100))
        }
        guard processExists(pid) else { throw Failure("\(name) exited during launch.") }
        let launched = ready()
        try quit(app)
        guard launched else { throw Failure("\(name) did not become ready during launch.") }
        print("\(name) finished launching and quit cleanly.")
    }
    return 0
}

do {
    exit(try await run())
} catch {
    FileHandle.standardError.write(Data("\(error.localizedDescription)\n".utf8))
    exit(1)
}
