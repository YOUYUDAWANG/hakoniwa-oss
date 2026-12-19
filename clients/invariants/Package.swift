// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "HakoniwaClientInvariants",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "HakoniwaClientInvariants", targets: ["HakoniwaClientInvariants"]),
    ],
    targets: [
        .target(name: "HakoniwaClientInvariants"),
        .testTarget(
            name: "HakoniwaClientInvariantsTests",
            dependencies: ["HakoniwaClientInvariants"]
        ),
    ]
)
