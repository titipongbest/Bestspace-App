package com.bestspace.vault.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.File
import java.nio.file.Files

class VaultTest {
    private fun tmp(): File = Files.createTempDirectory("bs").toFile()

    @Test fun scryptRfc7914Vector() {
        val out = Crypto.scrypt("password".toByteArray(), "NaCl".toByteArray(), 1024, 8, 16, 64)
        assertEquals(
            "fdbabe1c9d3472007856e7190d01e9fe7c6ad7cbc8237830e77376634b373162" +
                "2eaf30d92e22a3886ff109279d9830dac727afb94a83ee6d8360cbdfa2cc0640",
            Crypto.hex(out),
        )
    }

    @Test fun roundTripWithKeyfile() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        assertNotNull(v.create("pass-1234", useKeyfile = true))
        val data = ByteArray(Vault.CHUNK * 2 + 777) { (it * 31).toByte() }
        val fid = v.addFile(ByteArrayInputStream(data), "a/b\\..\\photo.jpg", "image/jpeg", null)
        assertEquals("photo.jpg", v.entry(fid)["name"])
        v.lock()

        try { v.unlock("wrong"); fail() } catch (e: WrongPassword) {}
        v.unlock("pass-1234")
        v.openReader(fid).use { r ->
            assertArrayEquals(data, r.asInputStream().readBytes())
            val b = ByteArray(10)
            r.readAt(Vault.CHUNK - 5L, b, 0, 10)
            assertArrayEquals(data.copyOfRange(Vault.CHUNK - 5, Vault.CHUNK + 5), b)
        }

        // ไม่มีไฟล์กุญแจ = เปิดไม่ได้แม้รหัสถูก
        v.lock()
        File(dir, "keys").deleteRecursively()
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
    }

    @Test fun deleteLeavesTombstone() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val fid = v.addFile(ByteArrayInputStream(byteArrayOf(1, 2, 3)), "x.bin", null, null)
        v.deleteMany(listOf(fid))
        assertTrue(!v.blob(fid).exists())
        assertTrue(v.index!!["tombstones"].asMap().containsKey(fid))
    }

    /** ตู้ที่สร้างจากโปรแกรมบนคอม (Python) ต้องเปิดได้ในมือถือ */
    @Test fun opensDesktopVault() {
        val src = File(javaClass.classLoader!!.getResource("desktop_vault/vault.json")!!.toURI()).parentFile!!
        val dir = tmp()
        src.copyRecursively(File(dir, "v"))
        val v = Vault(File(dir, "v"), null)
        v.unlock("test-pass-123")
        val (fid, e) = v.files().entries.first()
        assertEquals("src.bin", e.asMap()["name"])
        assertEquals("ภาพ", v.folders()[v.parentOf(fid)].asMap()["name"])
        val expect = ByteArray(256 * 9000) { it.toByte() }
        v.openReader(fid).use { assertArrayEquals(expect, it.asInputStream().readBytes()) }
    }
}
