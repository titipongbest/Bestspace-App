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

    /** สำเนากุญแจชื่อ bestspace*.key ในที่เก็บกุญแจ = ยังเปิดได้ → ต้องรายงานทุกไฟล์ให้ผู้ใช้เห็น */
    @Test fun keyfileCopiesAreAllReported() {
        val dir = tmp()
        val keys = File(dir, "keys")
        val v = Vault(File(dir, ".bestspace"), keys)
        v.create("pass-1234", useKeyfile = true)
        val main = File(keys, "bestspace.key")
        main.copyTo(File(keys, "bestspace-${v.keyfileFp()}.key"))
        File(keys, "other.key").writeText(main.readText())                // ชื่อไม่ขึ้นต้นด้วย bestspace = ไม่นับ
        assertEquals(2, v.keyfilePaths().size)
        v.lock()
        main.delete()
        v.unlock("pass-1234")                                             // สำเนายังเปิดได้
        assertEquals(1, v.keyfilePaths().size)
        v.lock()
        v.keyfilePaths().forEach { it.delete() }
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
    }

    @Test fun deleteLeavesTombstone() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val fid = v.addFile(ByteArrayInputStream(byteArrayOf(1, 2, 3)), "x.bin", null, null)
        v.deleteMany(listOf(fid), emptyList())
        assertTrue(!v.blob(fid).exists())
        assertTrue(v.index!!["tombstones"].asMap().containsKey(fid))
    }

    @Test fun shareAndPasswordAndText() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        v.create("pass-1234", useKeyfile = false)
        val d = v.createFolder("ทริป", null)
        val fid = v.addFile(ByteArrayInputStream("hello".toByteArray()), "a.txt", null, d)
        val bsx = java.io.ByteArrayOutputStream()
        v.exportShare(fid, bsx, "share-pw-1")
        v.deleteMany(emptyList(), listOf(d))
        assertTrue(v.files().isEmpty() && v.folders().isEmpty())
        try { v.importShare(bsx.toByteArray().inputStream(), "x.bsx", "wrong", null); fail() } catch (e: WrongPassword) {}
        val nid = v.importShare(bsx.toByteArray().inputStream(), "x.bsx", "share-pw-1", null)
        assertArrayEquals("hello".toByteArray(), v.readBytes(nid))
        assertEquals("bsx", v.entry(nid)["origin"])
        v.changePassword("pass-1234", "new-pass-99")
        v.lock()
        try { v.unlock("pass-1234"); fail() } catch (e: WrongPassword) {}
        v.unlock("new-pass-99")
        assertArrayEquals("hello".toByteArray(), v.readBytes(nid))
        val r = v.replaceBytes(nid, "แก้ไข".toByteArray())
        assertEquals("แก้ไข", String(v.readBytes(r)))
        val t = TextCodec.decode("ไทย\r\nTIS".toByteArray(charset("x-windows-874")))
        assertEquals("cp874", t.enc); assertTrue(t.crlf && t.exact)
        val lo = Lockout(v, File(dir, "cfg"))
        repeat(3) { lo.failed() }
        assertTrue(lo.waitLeft() > 25)
        assertEquals(3L, lo.succeeded().sinceOk)
    }

    /** เปลี่ยนรหัสแล้วเครื่องดับตรงจังหวะที่เขียนทับไฟล์เดิมไปแล้ว → เปิดใหม่ต้องกู้ได้ */
    @Test fun passwordChangeCrashRecovery() {
        val dir = tmp()
        val root = File(dir, ".bestspace")
        val v = Vault(root, null)
        v.create("pass-1234", useKeyfile = false)
        val fid = v.addFile(ByteArrayInputStream("data".toByteArray()), "a.txt", null, null)
        v.changePassword("pass-1234", "new-pass-99")
        v.lock()
        // จำลอง: vault.json ใหม่อยู่ใน .tmp แต่ vault.json ถูกเขียนทับด้วยข้อมูลสุ่มแล้ว (ดับก่อน rename)
        File(root, "vault.json").copyTo(File(root, "vault.json.tmp"))
        Vault.overwriteInPlace(File(root, "vault.json"))
        // จำลอง: index.enc เดิมถูกเขียนทับแล้ว แต่ .next ยังไม่ถูก rename
        File(root, "index.enc").copyTo(File(root, "index.enc.next"))
        Vault.overwriteInPlace(File(root, "index.enc"))
        val v2 = Vault(root, null)
        v2.unlock("new-pass-99")
        assertArrayEquals("data".toByteArray(), v2.readBytes(fid))
        assertTrue(!File(root, "vault.json.tmp").exists() && !File(root, "index.enc.next").exists())
    }

    @Test fun secureDeleteReportsHonestly() {
        val dir = tmp()
        val f = File(dir, "x.jpg").apply { writeBytes(ByteArray(3000) { 7 }) }
        assertTrue(Vault.secureDelete(f))
        assertTrue(!f.exists() && dir.listFiles()!!.isEmpty())          // ไม่มีไฟล์ชื่อสุ่มค้าง
        assertTrue(Vault.secureDelete(File(dir, "missing")))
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
