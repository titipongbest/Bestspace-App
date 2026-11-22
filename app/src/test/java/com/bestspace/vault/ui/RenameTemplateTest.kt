package com.bestspace.vault.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RenameTemplateTest {
    @Test
    fun singlePlainRenameUnchanged() {
        val t = RenameTarget("f1", "old.jpg", false, null)
        val res = RenameTemplate.resolveBatch("custom.png", listOf(t), emptyMap(), "2026-11-22")
        assertEquals(listOf("f1" to "custom.png"), res)
        assertFalse(RenameTemplate.hasTag("custom.png"))
    }

    @Test
    fun tagsPreserveExtensionAndFormatDate() {
        assertTrue(RenameTemplate.hasTag("<date>_<name>"))
        val t = RenameTarget("f1", "IMG_01.jpg", false, null)
        val res = RenameTemplate.resolveBatch("<date>_<name>", listOf(t), emptyMap(), "2026-11-22")
        assertEquals(listOf("f1" to "2026-11-22_IMG_01.jpg"), res)
    }

    @Test
    fun counterAutoSkipsExistingNamesInSameFolder() {
        val existing = mapOf<String?, Set<String>>(
            "d1" to setOf("2026-11-22_001.jpg", "2026-11-22_002.JPG")
        )
        val targets = listOf(
            RenameTarget("f1", "a.jpg", false, "d1"),
            RenameTarget("f2", "b.jpg", false, "d1"),
        )
        val res = RenameTemplate.resolveBatch("<date>_<counter>", targets, existing, "2026-11-22")
        assertEquals(
            listOf("f1" to "2026-11-22_003.jpg", "f2" to "2026-11-22_004.jpg"),
            res,
        )
    }

    @Test
    fun folderRenameAndDollarSignSafety() {
        val existing = mapOf<String?, Set<String>>(null to setOf("trip_001"))
        val targets = listOf(
            RenameTarget("d_1", "price\$100", true, null),
            RenameTarget("d_2", "notes", true, null),
        )
        val res = RenameTemplate.resolveBatch("trip_<counter>", targets, existing, "2026-11-22")
        assertEquals(listOf("d_1" to "trip_002", "d_2" to "trip_003"), res)

        val dollarRes = RenameTemplate.resolveBatch("<date>_<name>", listOf(targets[0]), emptyMap(), "2026-11-22")
        assertEquals(listOf("d_1" to "2026-11-22_price\$100"), dollarRes)
    }
}
