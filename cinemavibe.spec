# PyInstaller 設定（Mac: .app / Windows: フォルダ版 exe）
# 使い方: pyinstaller --noconfirm cinemavibe.spec
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("imageio_ffmpeg", include_py_files=False)  # ffmpeg 本体を同梱
hidden = collect_submodules("bleak") + ["websocket"]

a = Analysis(
    ["run.py"],
    pathex=[],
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
        bundle_identifier="com.cinemavibe.app",
        info_plist={
            "CFBundleDisplayName": "シネマバイブ",
            "CFBundleShortVersionString": "0.1.0",
            "NSHighResolutionCapable": True,
            # Bluetooth で TactSuit に直接送るために必要（無いと macOS がアプリを終了させる）
            "NSBluetoothAlwaysUsageDescription": "bHaptics TactSuit に振動を送るために Bluetooth を使います。",
        },
    )
