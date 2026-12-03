// swift-tools-version: 5.9
// シネマバイブ Mac 用の橋渡し: bHaptics 公式 Swift SDK（bhaptics-ios）→ Mac 版 bHaptics Player → スーツ
import PackageDescription

let package = Package(
    name: "CinemaVibeBridge",
    platforms: [.macOS(.v13)],
    dependencies: [
        .package(url: "https://github.com/bhaptics/bhaptics-ios", from: "1.0.1"),
    ],
    targets: [
        .executableTarget(
            name: "CinemaVibeBridge",
            dependencies: [.product(name: "Bhaptics", package: "bhaptics-ios")]
        ),
    ]
)
