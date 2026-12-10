#!/bin/zsh
# 编译「清灶」.app（无 Xcode 工程，swiftc 直编 + 手工 bundle）。
set -e
cd "$(dirname "$0")/.."
OUT=build/KitchenPass.app
rm -rf "$OUT"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources"
# 默认用系统 swiftc + 默认 SDK。若本机 CLT 损坏（编译器与 SDK 模块版本
# 不匹配），可用 A2UI_SWIFTC / A2UI_SDK 指向修补后的工具链。
SWIFTC="${A2UI_SWIFTC:-$(command -v swiftc)}"
SDK="${A2UI_SDK:-$(xcrun --show-sdk-path)}"
$SWIFTC -O \
  -sdk "$SDK" \
  -target arm64-apple-macos14.0 \
  app/Sources/A2UICore.swift app/Sources/A2UIClient.swift \
  app/Sources/Renderer.swift app/Sources/Perf.swift app/Sources/main.swift \
  -framework SwiftUI -framework AppKit -framework Combine \
  -o "$OUT/Contents/MacOS/KitchenPass"
cat > "$OUT/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>KitchenPass</string>
  <key>CFBundleIdentifier</key><string>voxlab.kitchenpass</string>
  <key>CFBundleName</key><string>清灶 Kitchen Pass</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticTermination</key><false/>
</dict>
</plist>
PLIST
echo "built $OUT"
