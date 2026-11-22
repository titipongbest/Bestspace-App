package com.bestspace.vault.ui

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class RenameTarget(
    val id: String,
    val oldName: String,
    val isDir: Boolean,
    val parent: String?,
)

/**
 * ระบบแปลง Tag สำหรับเปลี่ยนชื่อไฟล์/โฟลเดอร์ (รองรับทั้งทีละรายการและหลายรายการพร้อมกัน):
 *  • <name>    = ชื่อเดิม (ไม่รวมนามสกุลสำหรับไฟล์, ชื่อเต็มสำหรับโฟลเดอร์)
 *  • <date>    = วันที่ปัจจุบันรูปแบบ yyyy-MM-dd (ออฟไลน์จากนาฬิกาเครื่อง)
 *  • <counter> = เลขลำดับ 3 หลัก (001, 002, …) ข้ามชื่อที่ซ้ำกับรายการเดิมในโฟลเดอร์เดียวกันอัตโนมัติ
 */
object RenameTemplate {
    val TAGS = listOf(
        "<name>" to "ชื่อเดิม",
        "<date>" to "วันที่วันนี้",
        "<counter>" to "เลขลำดับ (001…)",
    )

    private val NAME_RX = Regex("<name>", RegexOption.IGNORE_CASE)
    private val DATE_RX = Regex("<date>", RegexOption.IGNORE_CASE)
    private val COUNTER_RX = Regex("<counter>", RegexOption.IGNORE_CASE)
    private val EXT_RX = Regex("\\.[A-Za-z0-9]{1,8}$")

    fun todayStr(now: Date = Date()): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(now)

    fun hasTag(pattern: String): Boolean =
        NAME_RX.containsMatchIn(pattern) || DATE_RX.containsMatchIn(pattern) || COUNTER_RX.containsMatchIn(pattern)

    fun splitName(fullName: String, isDir: Boolean): Pair<String, String> {
        if (isDir) return fullName to ""
        val dot = fullName.lastIndexOf('.')
        return if (dot > 0 && dot < fullName.lastIndex) {
            fullName.substring(0, dot) to fullName.substring(dot)
        } else {
            fullName to ""
        }
    }

    private fun patternHasExplicitExt(pattern: String): Boolean {
        val probe = COUNTER_RX.replace(DATE_RX.replace(NAME_RX.replace(pattern.trim(), "x"), "x"), "x")
        return EXT_RX.containsMatchIn(probe)
    }

    fun resolveBatch(
        pattern: String,
        targets: List<RenameTarget>,
        existingByParent: Map<String?, Set<String>>,
        dateStr: String = todayStr(),
    ): List<Pair<String, String>> {
        val raw = pattern.trim()
        if (raw.isEmpty() || targets.isEmpty()) return emptyList()

        // เปลี่ยนชื่อ 1 รายการแบบไม่ใช้ Tag → ทำงานเหมือนเดิม 100%
        if (targets.size == 1 && !hasTag(raw)) {
            return listOf(targets[0].id to raw)
        }

        val hasCounter = COUNTER_RX.containsMatchIn(raw)
        val explicitExt = patternHasExplicitExt(raw)
        val usedByParent = HashMap<String?, HashSet<String>>()
        for ((p, names) in existingByParent) {
            usedByParent[p] = HashSet(names.map { it.lowercase() })
        }

        var counter = 1
        val out = ArrayList<Pair<String, String>>(targets.size)

        for (t in targets) {
            val (stem, origExt) = splitName(t.oldName, t.isDir)
            val suffix = if (!t.isDir && origExt.isNotEmpty() && !explicitExt) origExt else ""
            val used = usedByParent.getOrPut(t.parent) { HashSet() }
            val stemEsc = Regex.escapeReplacement(stem)
            val dateEsc = Regex.escapeReplacement(dateStr)

            var candidate: String
            if (hasCounter) {
                while (true) {
                    val num = String.format(Locale.US, "%03d", counter)
                    var built = NAME_RX.replace(raw, stemEsc)
                    built = DATE_RX.replace(built, dateEsc)
                    built = COUNTER_RX.replace(built, num)
                    candidate = built.trim() + suffix
                    counter++
                    if (candidate.lowercase() !in used) break
                }
            } else {
                var built = NAME_RX.replace(raw, stemEsc)
                built = DATE_RX.replace(built, dateEsc)
                val base = built.trim()
                candidate = base + suffix
                if (targets.size > 1 && candidate.lowercase() in used) {
                    var n = 1
                    while (true) {
                        val alt = "${base}_${String.format(Locale.US, "%03d", n)}$suffix"
                        n++
                        if (alt.lowercase() !in used) {
                            candidate = alt
                            break
                        }
                    }
                }
            }
            used.add(candidate.lowercase())
            out.add(t.id to candidate)
        }
        return out
    }
}
