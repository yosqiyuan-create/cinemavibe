package com.urushihara.cinemavibe

import org.json.JSONObject

/** 配置データ layout.json（Mac / Windows 版と同じファイルをアプリに同梱）。 */
class MotorInfo(val index: Int, val sdkIndex: Int, val bleSlot: Int?, val regions: Set<String> = emptySet())

class DeviceInfo(val id: String, val name: String, val sdkType: Int, val motors: List<MotorInfo>)

class Layout(val id: String, val devices: Map<String, DeviceInfo>) {
    fun count(dev: String): Int = devices[dev]?.motors?.size ?: 0

    companion object {
        /** SDK の機器番号 → 台本のデバイス名 */
        val SDK_TO_DEVICE = mapOf(0 to "vest", 1 to "arm_l", 2 to "arm_r", 6 to "foot_l", 7 to "foot_r")
        val DEVICE_NAMES = mapOf("vest" to "ベスト", "arm_l" to "左腕", "arm_r" to "右腕",
            "foot_l" to "左足", "foot_r" to "右足")

        fun parse(text: String): Layout {
            val root = JSONObject(text)
            val devs = LinkedHashMap<String, DeviceInfo>()
            val jd = root.getJSONObject("devices")
            for (key in jd.keys()) {
                val d = jd.getJSONObject(key)
                val ms = d.getJSONArray("motors")
                val motors = ArrayList<MotorInfo>()
                for (i in 0 until ms.length()) {
                    val m = ms.getJSONObject(i)
                    val idx = m.getInt("index")
                    val sdk = m.optJSONObject("sdk")
                    val slot = if (m.has("ble_slot") && !m.isNull("ble_slot")) m.getInt("ble_slot") else null
                    val regs = HashSet<String>()
                    m.optJSONArray("regions")?.let { a -> for (j in 0 until a.length()) regs.add(a.getString(j)) }
                    motors.add(MotorInfo(idx, sdk?.optInt("index", idx) ?: idx, slot, regs))
                }
                devs[key] = DeviceInfo(key, d.optString("name", key), d.optInt("sdk_device_type", -1), motors)
            }
            return Layout(root.optString("id"), devs)
        }
    }
}
