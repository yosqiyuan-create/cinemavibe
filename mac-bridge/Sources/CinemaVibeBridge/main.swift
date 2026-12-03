// シネマバイブ Mac 用の橋渡しプログラム（本体の Python アプリから起動される）。
//
// 標準入力から1行1件の JSON 命令を受け取り、bHaptics 公式 Swift SDK（BhapticsKit）に渡す。
// macOS では SDK が同じ Mac で動いている bHaptics Player に自動で接続し、Player がスーツを動かす。
//
//   {"cmd":"init","appId":"...","apiKey":"..."}        → {"ok":true,"player":true}
//   {"cmd":"devices"}                                   → {"player":true,"devices":[{...}]}
//   {"cmd":"dot","position":0,"duration":60,"values":[0,..]}  （返事なし。速さ優先）
//   {"cmd":"stop"}                                      （返事なし）
//   {"cmd":"quit"}
import Foundation
import BhapticsPlugin

final class Bridge: NSObject, BhapticsKitDelegate {
    var kit: BhapticsKit!
    let out = FileHandle.standardOutput
    let lock = NSLock()

    override init() {
        super.init()
        kit = BhapticsKit(delegate: self)
    }

    func reply(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        lock.lock()
        out.write(data)
        out.write("\n".data(using: .utf8)!)
        lock.unlock()
    }

    func devicesJSON() -> [[String: Any]] {
        return kit.getDevices().map { d in
            ["name": d.name, "type": d.deviceType, "connected": d.connected,
             "paired": d.paired, "battery": d.battery]
        }
    }

    func handle(_ line: String) {
        guard let data = line.data(using: .utf8),
              let msg = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let cmd = msg["cmd"] as? String else {
            reply(["error": "命令を読めません: \(line)"])
            return
        }
        switch cmd {
        case "init":
            let appId = msg["appId"] as? String ?? ""
            let apiKey = msg["apiKey"] as? String ?? ""
            let sem = DispatchSemaphore(value: 0)
            var ok = false
            Task {
                ok = await self.kit.initialize(appId: appId, apiKey: apiKey, defaultSetting: "")
                sem.signal()
            }
            _ = sem.wait(timeout: .now() + 15)
            // Player への接続には少し時間がかかるので最大 5 秒待つ
            var player = kit.isPlayerConnected()
            var waited = 0
            while !player && waited < 50 {
                Thread.sleep(forTimeInterval: 0.1)
                waited += 1
                player = kit.isPlayerConnected()
            }
            reply(["ok": ok, "player": player])
        case "devices":
            reply(["player": kit.isPlayerConnected(), "devices": devicesJSON()])
        case "dot":
            let pos = msg["position"] as? Int ?? 0
            let dur = msg["duration"] as? Int ?? 60
            let values = (msg["values"] as? [Any] ?? []).map { ($0 as? NSNumber)?.intValue ?? 0 }
            _ = kit.playDot(position: pos, durationMillis: dur, arr: values)
        case "stop":
            kit.stopAll()
            kit.turnOffMotors()
        case "quit":
            kit.stopAll()
            exit(0)
        default:
            reply(["error": "未知の命令: \(cmd)"])
        }
    }

    // BhapticsKitDelegate（接続状態の変化は devices 命令で問い合わせるので、ここでは記録だけ）
    func bHapticsKit(_ kit: BhapticsKit, bleStateChange state: Bool) {}
    func bHapticsKit(_ kit: BhapticsKit, deviceStateUpdated devices: [BhapticsDevice]) {
        reply(["event": "devices", "devices": devicesJSON()])
    }
    func bHapticsKit(_ kit: BhapticsKit, didConnect device: BhapticsDevice) {
        reply(["event": "connect", "name": device.name])
    }
    func bHapticsKit(_ kit: BhapticsKit, didDisconnect device: BhapticsDevice) {
        reply(["event": "disconnect", "name": device.name])
    }
    func bHapticsKit(_ kit: BhapticsKit, didFailToConnect device: BhapticsDevice, error: Error?) {
        reply(["event": "fail", "name": device.name, "error": error.map { "\($0)" } ?? ""])
    }
}

let bridge = Bridge()
let queue = DispatchQueue(label: "stdin")
queue.async {
    while let line = readLine(strippingNewline: true) {
        if line.isEmpty { continue }
        bridge.handle(line)
    }
    exit(0)  // 本体が終了したら一緒に終わる
}
dispatchMain()
