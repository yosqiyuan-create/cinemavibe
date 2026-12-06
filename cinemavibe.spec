# PyInstaller 設定（Mac: .app / Windows: フォルダ版 exe）
# 使い方: pyinstaller --noconfirm cinemavibe.spec
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

sys.path.insert(0, os.path.abspath("."))
from cinemavibe import __version__  # noqa: E402

datas = collect_data_files("imageio_ffmpeg", include_py_files=False)  # ffmpeg 本体を同梱
datas += [("cinemavibe/default_data", "cinemavibe/default_data")]       # 配置・パターン集・ジャンルの初期値
hidden = collect_submodules("bleak") + collect_submodules("pycdlib") + ["websocket"]
try:
    hidden += collect_submodules("bhaptics_python")
    datas += collect_data_files("bhaptics_python")
except Exception:
    pass

binaries = []
# Mac: 公式 Swift SDK の橋渡し（scripts/build_mac.sh が先に作る）を .app に同梱
bridge = "mac-bridge/.build/release/CinemaVibeBridge"
if sys.platform == "darwin" and os.path.exists(bridge):
    binaries.append((bridge, "."))

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "scipy"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="CinemaVibe",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="CinemaVibe", upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="CinemaVibe.app",
        icon="assets/CinemaVibe.icns",
        bundle_identifier="com.urushihara.cinemavibe",
        info_plist={
            "CFBundleDisplayName": "シネマバイブ",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "13.0",
            "NSHighResolutionCapable": True,
            # Bluetooth（予備の BLE 直接ルート）を使うために必要（無いと macOS がアプリを終了させる）
            "NSBluetoothAlwaysUsageDescription": "bHaptics TactSuit に振動を送るために Bluetooth を使います。",
        },
    )
