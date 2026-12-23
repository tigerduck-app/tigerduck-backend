// Writes src/lib/apple-models.json: Apple model identifiers ("iPhone18,1") to product names.
// Run on a Mac with the newest Xcode after Apple ships a device (check-apple-models.sh says which are missing): swift scripts/apple-models.swift

import Foundation
import UniformTypeIdentifiers

func output(_ tool: String, _ arguments: [String]) throws -> String {
    let process = Process(), pipe = Pipe()
    process.executableURL = URL(fileURLWithPath: tool)
    process.arguments = arguments
    process.standardOutput = pipe
    try process.run()
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { fatalError("\(tool) failed") }
    return String(decoding: data, as: UTF8.self)
}

var names: [String: String] = [:]

let developer = try output("/usr/bin/xcode-select", ["-p"]).trimmingCharacters(in: .newlines)
for platform in ["iPhoneOS", "WatchOS"] {
    let database = "\(developer)/Platforms/\(platform).platform/usr/standalone/device_traits.db"
    let rows = try output("/usr/bin/sqlite3", ["-readonly", "-separator", "\t", database, "SELECT ProductType, ProductDescription FROM Devices"])
    for row in rows.split(separator: "\n") {
        let columns = row.split(separator: "\t").map(String.init)
        guard columns.count == 2 else { continue }
        // Xcode lists some iPads once per memory size: "iPad17,1-A".
        names[columns[0].replacing(#/-[A-Z]$/#, with: "")] = columns[1]
    }
}

// Xcode has no list of Macs. macOS names them "MacBook Air", and the size and year are in the type's
// identifier: "com.apple.macbookair-13-2026".
let macs = [("Mac", 13...20), ("MacBookAir", 8...10), ("MacBookPro", 15...18), ("Macmini", 8...9), ("iMac", 19...21), ("iMacPro", 1...1), ("MacPro", 7...7)]
for (family, majors) in macs {
    for major in majors {
        for minor in 1...20 {
            let code = "\(family)\(major),\(minor)"
            let types = UTType.types(tag: code, tagClass: UTTagClass(rawValue: "com.apple.device-model-code"), conformingTo: nil)
            guard let type = types.first(where: { !$0.isDynamic }), let name = type.localizedDescription else { continue }
            let parts = type.identifier.split(separator: "-")
            let size = parts.first { $0.count == 2 && Int($0) != nil }.map { " \($0)-inch" } ?? ""
            let year = parts.first { $0.count == 4 && Int($0) != nil }.map { " (\($0))" } ?? ""
            names[code] = name + size + year
        }
    }
}

let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
try (encoder.encode(names) + Data("\n".utf8)).write(to: URL(fileURLWithPath: "src/lib/apple-models.json"))
print("\(names.count) models")
