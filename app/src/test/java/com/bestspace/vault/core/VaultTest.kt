package com.bestspace.vault.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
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

    @Test fun keyfileReadFromRememberedLocation() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        val kf = v.create("pass-1234", useKeyfile = true)!!
        val fp = v.keyfileFp()!!
        val usb = File(dir, "usb").apply { mkdirs() }
        val moved = File(usb, "my.key"); assertTrue(kf.renameTo(moved))   // ไม่มีสำเนาข้างตู้แล้ว
        v.lock()
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
        v.keyLocator = { f -> if (f == fp) Keyfiles.read(moved) else null }
        v.unlock("pass-1234")
        assertNotNull(v.keySecret()); assertEquals(fp, Keyfiles.fp(v.keySecret()!!))
        v.lock()
        moved.delete()                                                  // ถอดแฟลชไดรฟ์ / ไม่มีเน็ต
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
        v.keyLocator = { ByteArray(32) { 7 } }                          // กุญแจผิด = ไม่รับ
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
        v.keyLocator = { throw java.io.IOException("offline") }
        try { v.unlock("pass-1234"); fail() } catch (e: KeyfileMissing) {}
    }

    @Test fun folderPinSurvivesReopen() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        v.create("pass-1234", useKeyfile = false)
        val a = v.createFolder("A", null); val b = v.createFolder("B", null)
        v.setFoldersPinned(listOf(b), true)
        v.lock(); v.unlock("pass-1234")
        assertEquals(true, (v.folders()[b] as Map<*, *>)["pinned"])
        assertEquals(null, (v.folders()[a] as Map<*, *>)["pinned"])
        v.setFoldersPinned(listOf(b), false)
        v.lock(); v.unlock("pass-1234")
        assertEquals(null, (v.folders()[b] as Map<*, *>)["pinned"])
        v.lock()
    }

    @Test fun detectsIndexRollback() {
        val dir = tmp()
        val store = GenStore(File(dir, "cfg/seen.json"))
        fun open() = Vault(File(dir, ".bestspace"), null).also { it.genStore = store }
        var v = open(); v.create("pass-1234", useKeyfile = false)
        val a = v.addFile(ByteArrayInputStream("A".toByteArray()), "a.txt", "text/plain", null)
        val idx = File(dir, ".bestspace/index.enc"); val old = idx.readBytes()      // คลาวด์เก็บฉบับเก่าไว้
        v.addFile(ByteArrayInputStream("B".toByteArray()), "b.txt", "text/plain", null)
        v.deleteMany(listOf(a), emptyList()); v.lock()
        v = open(); v.unlock("pass-1234"); assertEquals(null, v.rollback); v.lock()
        idx.writeBytes(old)                                                       // ย้อนเวอร์ชัน
        v = open(); v.unlock("pass-1234"); val rb = v.rollback!!; assertTrue(rb.first < rb.second); v.lock()
        v = open(); v.unlock("pass-1234"); assertEquals(null, v.rollback)            // เตือนครั้งเดียว
        v.addFile(ByteArrayInputStream("C".toByteArray()), "c.txt", "text/plain", null); v.lock()
        v = open(); v.unlock("pass-1234"); assertEquals(null, v.rollback); v.lock()
        val (m, _) = Vault.mergeIndex(linkedMapOf("gen" to 3L, "vid" to "b"), linkedMapOf("gen" to 9L, "vid" to "a"))
        assertEquals(9L, m["gen"]); assertEquals("a", m["vid"])
        val w = Vault(File(dir, ".bestspace"), null); w.unlock("pass-1234"); assertEquals(null, w.rollback)   // ไม่ตั้ง store = ไม่ตรวจ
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

    /** ถูกขัดจังหวะกลางการนำเข้า (เข้ารหัสค้าง / ยังไม่ลงดัชนี) → ปลดล็อคครั้งหน้าเก็บกวาด ไม่แตะไฟล์ที่ลงดัชนีแล้ว */
    @Test fun interruptedImportIsCleanedOnUnlock() {
        val dir = tmp()
        val root = File(dir, ".bestspace")
        val j = Journal(File(dir, "cfg/jobs.json"))
        val v = Vault(root, null).also { it.journal = j }
        v.create("pass-1234", useKeyfile = false)
        val keep = v.addFile(ByteArrayInputStream("keep".toByteArray()), "keep.txt", null, null)
        assertTrue(j.entries().isEmpty())                                  // สำเร็จ = ไม่มีงานค้าง
        // จำลอง: ดับหลังเขียนไฟล์เข้ารหัสเสร็จ แต่ก่อนบันทึกดัชนี + อีกไฟล์ดับกลางการเข้ารหัส (.tmp)
        val orphan = "0123456789abcdef0123456789abcdef"
        val half = "fedcba9876543210fedcba9876543210"
        File(root, "files/$orphan.bsf").writeBytes(ByteArray(5000) { 1 })
        File(root, "files/$half.tmp").writeBytes(ByteArray(3000) { 2 })
        val me = root.canonicalPath
        // งานของโปรเซสก่อน (ถูกฆ่าไปแล้ว) = เขียนลงไฟล์ตรงๆ ไม่ใช่งานที่ยังวิ่งอยู่
        j.file.writeText(Json.write(linkedMapOf(
            "a1" to linkedMapOf("k" to "vfid", "vault" to me, "fid" to orphan),
            "a2" to linkedMapOf("k" to "vfid", "vault" to me, "fid" to half),
            "a3" to linkedMapOf("k" to "vfid", "vault" to me, "fid" to keep),   // ดับหลังลงดัชนีแล้ว → ต้องเก็บไว้
            "a4" to linkedMapOf("k" to "out", "p" to "/x/.bestspace-aa.part"))))  // ของงานส่งออก – ไม่ใช่หน้าที่ของตู้
        // งานที่ยังวิ่งอยู่ในโปรเซสนี้ (เช่น หน้าจอถูกปิดแต่งานยังทำต่อ) → ห้ามแตะ
        val running = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        File(root, "files/$running.tmp").writeBytes(ByteArray(10) { 3 })
        j.add(linkedMapOf("k" to "vfid", "vault" to me, "fid" to running))
        v.lock()
        val v2 = Vault(root, null).also { it.journal = j }
        v2.unlock("pass-1234")
        assertEquals(2, v2.recoverInterrupted())
        assertTrue(!File(root, "files/$orphan.bsf").exists() && !File(root, "files/$half.tmp").exists())
        assertArrayEquals("keep".toByteArray(), v2.readBytes(keep))
        assertTrue(File(root, "files/$running.tmp").exists())
        assertEquals(listOf("out", "vfid"), j.entries().values.map { it["k"] }.sortedBy { it.toString() })
    }

    @Test fun backupIsAtomicAndVerified() {
        val dir = tmp()
        val j = Journal(File(dir, "jobs.json"))
        val v = Vault(File(dir, ".bestspace"), null).also { it.journal = j }
        v.create("pass-1234", useKeyfile = false)
        val data = ByteArray(Vault.CHUNK + 99) { (it * 7).toByte() }
        val fid = v.addFile(ByteArrayInputStream(data), "a.bin", null, null)
        val dest = File(dir, "bk").apply { mkdirs() }
        val t = v.backup(dest)
        assertEquals(listOf(t.name), dest.list()!!.toList())                // ไม่มี .part ค้าง
        assertTrue(!t.name.endsWith(".part") && j.entries().isEmpty())
        val v2 = Vault(t, null); v2.unlock("pass-1234")
        assertArrayEquals(data, v2.readBytes(fid))
    }

    /** ลำดับที่จัดเอง + ภาพปกโฟลเดอร์: เก็บในดัชนี, ย้ายโฟลเดอร์แล้วล้างลำดับ, แก้ข้อความแล้วตำแหน่งคงเดิม, เปิดใหม่ยังอยู่ */
    @Test fun customOrderAndFolderCover() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val d = v.createFolder("ทริป", null)
        val a = v.addBytes("a".toByteArray(), "a.txt", d)
        val b = v.addBytes("b".toByteArray(), "b.txt", d)
        val c = v.addBytes("c".toByteArray(), "c.txt", d)
        v.setOrder(listOf(c, a, b))
        assertEquals(listOf(1.0, 2.0, 0.0), listOf(a, b, c).map { v.entry(it)["pos"] })
        val a2 = v.replaceBytes(a, "a2".toByteArray())
        assertEquals(1.0, v.entry(a2)["pos"])
        v.move(listOf(b), emptyList(), null)
        assertTrue(!v.entry(b).containsKey("pos"))
        v.setFolderCover(d, c)
        try { v.setFolderCover(d, "nope"); fail() } catch (e: VaultException) {}
        v.lock(); v.unlock("pass-1234")
        assertEquals(c, v.folders()[d].asMap()["cover"])
        assertEquals(0.0, v.entry(c)["pos"])
        v.setFolderCover(d, null)
        assertTrue(!v.folders()[d].asMap().containsKey("cover"))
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

    /** นำเข้า .bsx เดิมซ้ำหลังลบ: ต้องได้รหัสไฟล์ใหม่ (ไม่ติด tombstone → ไม่หายเองตอนรวมดัชนีกับเครื่องอื่น)
     *  และคีย์ของไฟล์ในตู้ต้องไม่ใช่คีย์ของผู้ส่ง */
    @Test fun reimportedShareSurvivesTombstoneMerge() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val data = ByteArray(Vault.CHUNK + 4321) { (it * 7).toByte() }
        val src = v.addFile(ByteArrayInputStream(data), "clip.mp4", null, null)
        val bsx = java.io.ByteArrayOutputStream().also { v.exportShare(src, it, "share-pw-1") }.toByteArray()
        try { v.importShare(bsx.inputStream(), "x.bsx", "share-pw-1", null); fail() } catch (e: VaultException) {}  // ต้นฉบับยังอยู่
        v.deleteMany(listOf(src), emptyList())
        val a = v.importShare(bsx.inputStream(), "x.bsx", "share-pw-1", null)
        assertTrue(a != src)
        try { v.importShare(bsx.inputStream(), "x.bsx", "share-pw-1", null); fail() } catch (e: VaultException) {}  // ซ้ำ
        v.deleteMany(listOf(a), emptyList())
        val b = v.importShare(bsx.inputStream(), "x.bsx", "share-pw-1", null)
        assertTrue(b != src && b != a)
        assertArrayEquals(data, v.readBytes(b))
        // รวมกับดัชนีของ "อีกเครื่อง" ที่มี tombstone ของไฟล์เดิม → ไฟล์ที่นำเข้าใหม่ต้องยังอยู่
        @Suppress("UNCHECKED_CAST")
        val other = Json.obj(Json.write(v.index!!)).also { it["files"] = linkedMapOf<String, Any?>() }
        val (merged, _) = Vault.mergeIndex(Json.obj(Json.write(v.index!!)), other)
        assertTrue(merged["files"].asMap().containsKey(b))
        assertTrue(v.filesDir.listFiles()!!.none { it.name.endsWith(".tmp") })
    }

    /** นำเข้าจำนวนมาก: ลงดัชนีทีละชุด – ชุดที่ยังไม่ลงดัชนีตอนดับ ถูกเก็บกวาด, ชุดที่ลงแล้วอยู่ครบ */
    @Test fun batchedCommitAndInterruptedBatch() {
        val dir = tmp()
        val root = File(dir, ".bestspace")
        val j = Journal(File(dir, "cfg/jobs.json"))
        val v = Vault(root, null).also { it.journal = j }
        v.create("pass-1234", useKeyfile = false)
        val batch = (0 until 40).map { v.encryptPending(ByteArrayInputStream("f$it".toByteArray()), "f$it.txt", null, null) }
        assertEquals(40, j.entries().size)
        val before = v.indexFile.lastModified()
        v.commitPending(batch)
        assertTrue(j.entries().isEmpty())
        assertEquals(40, v.files().size)
        assertArrayEquals("f7".toByteArray(), v.readBytes(batch[7].fid))
        // ชุดที่สองเข้ารหัสแล้วแต่ "ดับ" ก่อนลงดัชนี (จำลอง: งานของโปรเซสเก่า)
        val lost = (0 until 5).map { v.encryptPending(ByteArrayInputStream("g$it".toByteArray()), "g$it.txt", null, null) }
        val stale = j.entries()
        v.lock()
        val v2 = Vault(root, null).also { it.journal = j }
        // งานใน journal เป็นของโปรเซสนี้ (live) → จำลองว่าเป็นของโปรเซสเก่า: ลบออก (ล้างสถานะ live) แล้วเขียนกลับ
        stale.keys.forEach { j.remove(it) }
        j.file.writeText(Json.write(LinkedHashMap<String, Any?>(stale)))
        v2.unlock("pass-1234")
        assertEquals(5, v2.recoverInterrupted())
        assertEquals(40, v2.files().size)
        lost.forEach { assertTrue(!v2.blob(it.fid).exists()) }
        assertTrue(before <= v2.indexFile.lastModified())
    }

    @Test fun charArrayOverloadsAndVerifyPassword() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        val p1 = "char-pass-1".toCharArray()
        assertNull(v.create(p1, useKeyfile = false))
        Crypto.wipe(p1)
        val fid = v.addBytes("secret".toByteArray(), "s.txt", null)
        v.lock()

        val checker = Vault(File(dir, ".bestspace"), File(dir, "keys"))
        val wrong = "wrong-pw".toCharArray()
        try { checker.verifyPassword(wrong); fail() } catch (_: WrongPassword) {} finally { Crypto.wipe(wrong) }
        val ok = "char-pass-1".toCharArray()
        checker.verifyPassword(ok)
        Crypto.wipe(ok)
        assertTrue(!checker.isUnlocked)

        val pAdd = "char-pass-1".toCharArray()
        v.unlock(pAdd.copyOf())
        assertArrayEquals("secret".toByteArray(), v.readBytes(fid))
        v.addKeyfile(pAdd)
        Crypto.wipe(pAdd)
        v.lock()

        File(dir, "keys").deleteRecursively()
        val missingCheck = "char-pass-1".toCharArray()
        try { checker.verifyPassword(missingCheck); fail() } catch (_: KeyfileMissing) {} finally { Crypto.wipe(missingCheck) }
    }

    @Test fun metaCrashRecoveryWhenMetaFileMissing() {
        val dir = tmp()
        val root = File(dir, ".bestspace")
        val v = Vault(root, null)
        v.create("pass-1234", useKeyfile = false)
        val fid = v.addBytes("hello".toByteArray(), "a.txt", null)
        v.lock()

        File(root, "vault.json").copyTo(File(root, "vault.json.tmp"))
        assertTrue(File(root, "vault.json").delete())

        val v2 = Vault(root, null)
        assertTrue(v2.exists())
        v2.unlock("pass-1234")
        assertArrayEquals("hello".toByteArray(), v2.readBytes(fid))
        assertTrue(File(root, "vault.json").isFile && !File(root, "vault.json.tmp").exists())
    }

    @Test fun mergeConflictsPreservesConflictOnSaveFailureAndSyncDistinguishesRekey() {
        val dir = tmp()
        val root = File(dir, ".bestspace")
        val v = Vault(root, null)
        v.create("pass-1234", useKeyfile = false)
        v.addBytes("one".toByteArray(), "1.txt", null)
        val snap = File(root, "index.enc").readBytes()
        v.addBytes("two".toByteArray(), "2.txt", null)

        val conflict = File(root, "index (conflicted copy).enc")
        conflict.writeBytes(snap)
        root.setWritable(false)
        try {
            try { v.mergeConflicts(); fail() } catch (_: Exception) {}
            assertTrue(conflict.exists())
        } finally {
            root.setWritable(true)
        }
        val rep = v.mergeConflicts()
        assertEquals(1, rep.merged)
        assertTrue(!conflict.exists())

        // Truncated index.enc (partial sync) must NOT masquerade as RemoteRekey
        val good = File(root, "index.enc").readBytes()
        File(root, "index.enc").writeBytes(good.copyOf(20))
        try { v.syncFromDisk(); fail() }
        catch (e: RemoteRekey) { fail("truncated index must not throw RemoteRekey") }
        catch (_: CorruptData) {}

        // Index sealed by another key must throw RemoteRekey
        val otherDir = tmp()
        val other = Vault(File(otherDir, ".bestspace"), null)
        other.create("other-pass", useKeyfile = false)
        File(root, "index.enc").writeBytes(File(otherDir, ".bestspace/index.enc").readBytes())
        try { v.syncFromDisk(); fail() } catch (_: RemoteRekey) {}
        File(root, "index.enc").writeBytes(good)
    }

    @Test fun zeroByteFileVerifiesGcmTag() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val fid = v.addBytes(ByteArray(0), "empty.txt", null)
        assertArrayEquals(ByteArray(0), v.readBytes(fid))

        val blob = v.blob(fid)
        val bytes = blob.readBytes()
        bytes[bytes.size - 1] = (bytes[bytes.size - 1].toInt() xor 0xFF).toByte()
        blob.writeBytes(bytes)
        try { v.readBytes(fid); fail() } catch (_: CorruptData) {}
    }

    @Test fun perFolderViewSettingsPersistInEncryptedIndex() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val d1 = v.createFolder("Work", null)
        val d2 = v.createFolder("Travel", null)

        assertEquals(0 to 3, v.folderView(null))
        assertEquals(0 to 3, v.folderView(d1))
        assertEquals(0 to 3, v.folderView(d2))

        v.setFolderView(null, sort = 2, cols = 5)
        v.setFolderView(d1, sort = 4, cols = 2)
        v.setFolderView(d2, sort = 1, cols = 9) // clamped to 6
        v.lock()

        v.unlock("pass-1234")
        assertEquals(2 to 5, v.folderView(null))
        assertEquals(4 to 2, v.folderView(d1))
        assertEquals(1 to 6, v.folderView(d2))

        v.setFolderView(d1, sort = 0, cols = 3)
        assertEquals(0 to 3, v.folderView(d1))
        assertEquals(2 to 5, v.folderView(null))
        assertEquals(1 to 6, v.folderView(d2))
    }

    @Test fun folderStatsCountsNestedItemsAndSizes() {
        val dir = tmp()
        val v = Vault(File(dir, ".bestspace"), null)
        v.create("pass-1234", useKeyfile = false)
        val rootDir = v.createFolder("Trips", null)
        val sub1 = v.createFolder("Japan", rootDir)
        val sub2 = v.createFolder("Tokyo", sub1)
        val otherDir = v.createFolder("Other", null)

        v.addBytes(ByteArray(100), "a.jpg", rootDir)
        v.addBytes(ByteArray(250), "b.mp4", sub1)
        v.addBytes(ByteArray(50), "notes.txt", sub2)
        v.addBytes(ByteArray(999), "outside.jpg", otherDir)
        v.setFoldersPinned(listOf(rootDir), true)

        val st = v.folderStats(rootDir)!!
        assertEquals("Trips", st.name)
        assertTrue(st.created > 0.0)
        assertTrue(st.pinned)
        assertEquals(3, st.totalFiles)
        assertEquals(1, st.directFiles)
        assertEquals(2, st.subDirs)
        assertEquals(1, st.directDirs)
        assertEquals(400L, st.totalBytes)
        assertEquals(1, st.byKind["image"])
        assertEquals(1, st.byKind["video"])
        assertEquals(1, st.byKind["doc"])

        val leaf = v.folderStats(sub2)!!
        assertEquals(1, leaf.totalFiles)
        assertEquals(1, leaf.directFiles)
        assertEquals(0, leaf.subDirs)
        assertEquals(0, leaf.directDirs)
        assertEquals(50L, leaf.totalBytes)
        assertEquals(false, leaf.pinned)

        assertNull(v.folderStats("dir-nonexistent"))
        v.lock()
        assertNull(v.folderStats(rootDir))
    }

    /** จำลอง VaultStore บนคลาวด์ (เช่น PocketCloudDocumentsProvider) แบบอ่าน-เขียนในหน่วยความจำ */
    private class MemoryRemoteStore(override val id: String = "saf|mock|cloud") : VaultStore {
        override val displayPath: String = "☁ PocketCloud / .bestspace"
        override val isRemote: Boolean = true
        override val localRoot: File? = null

        val files = LinkedHashMap<String, ByteArray>()
        val dirs = LinkedHashSet<String>().apply { add("") }
        var randomReads = 0
        var randomBytesRead = 0L

        private fun norm(p: String) = p.trim('/').replace('\\', '/')

        override fun exists(relPath: String): Boolean {
            val c = norm(relPath)
            return c in files || c in dirs
        }

        override fun isDir(relPath: String): Boolean = norm(relPath) in dirs

        override fun sizeOf(relPath: String): Long = files[norm(relPath)]?.size?.toLong() ?: 0L

        override fun readBytes(relPath: String): ByteArray =
            files[norm(relPath)]?.copyOf() ?: throw java.io.FileNotFoundException(relPath)

        override fun openInput(relPath: String): java.io.InputStream =
            readBytes(relPath).inputStream()

        override fun openRandomRead(relPath: String): RandomReadSource {
            val data = files[norm(relPath)] ?: throw java.io.FileNotFoundException(relPath)
            return object : RandomReadSource {
                override val length: Long = data.size.toLong()
                override fun readFullyAt(offset: Long, buf: ByteArray, off: Int, len: Int) {
                    if (offset < 0 || offset + len > data.size) throw CorruptData("EOF")
                    System.arraycopy(data, offset.toInt(), buf, off, len)
                    randomReads++
                    randomBytesRead += len
                }
                override fun close() {}
            }
        }

        override fun ensureDirs() {
            dirs.add("")
            dirs.add("files")
        }

        override fun writeAtomic(relPath: String, data: ByteArray, secureReplace: Boolean) {
            val c = norm(relPath)
            if (c.contains('/')) dirs.add(c.substringBeforeLast('/'))
            files[c] = data.copyOf()
        }

        override fun <T> writeStream(relPath: String, writer: (java.io.OutputStream) -> T): T {
            val c = norm(relPath)
            if (c.contains('/')) dirs.add(c.substringBeforeLast('/'))
            val baos = ByteArrayOutputStream()
            val res = writer(baos)
            files[c] = baos.toByteArray()
            return res
        }

        override fun delete(relPath: String, secure: Boolean): Boolean {
            val c = norm(relPath)
            files.remove(c)
            dirs.remove(c)
            return true
        }

        override fun rename(relPath: String, newName: String): Boolean {
            val c = norm(relPath)
            val data = files.remove(c) ?: return false
            val target = if (c.contains('/')) "${c.substringBeforeLast('/')}/$newName" else newName
            if (target in files) return false // จำลอง SAF ที่ไม่ยอมทับชื่อเดิมตอน rename
            files[target] = data
            return true
        }

        override fun list(relDir: String): List<StoreEntry> {
            val prefix = norm(relDir)
            val seen = LinkedHashMap<String, StoreEntry>()
            for ((k, v) in files) {
                val rest = when {
                    prefix.isEmpty() -> k
                    k.startsWith("$prefix/") -> k.removePrefix("$prefix/")
                    else -> continue
                }
                if ('/' !in rest) seen[rest] = StoreEntry(rest, v.size.toLong(), 0L, false)
            }
            for (d in dirs) {
                if (d.isEmpty() || d == prefix) continue
                val rest = when {
                    prefix.isEmpty() -> d
                    d.startsWith("$prefix/") -> d.removePrefix("$prefix/")
                    else -> continue
                }
                if ('/' !in rest && rest.isNotEmpty()) seen[rest] = StoreEntry(rest, 0L, 0L, true)
            }
            return seen.values.toList()
        }
    }

    @Test fun remoteStoreFullReadWriteAndRandomAccessSeek() {
        val scratch = tmp()
        val store = MemoryRemoteStore()
        val v = Vault(store, null).apply { scratchDir = scratch }
        assertFalse(v.exists())
        v.create("cloud-pass-1234", useKeyfile = false)
        assertTrue(v.exists())
        assertTrue(v.isRemote)
        assertNull(v.localRoot)

        // สร้างไฟล์ขนาด ~2.3 MiB (3 ก้อน) เพื่อทดสอบสตรีม/กรอแบบ random-access
        val big = ByteArray(2 * Vault.CHUNK + 300_000) { ((it * 31 + 7) and 0xFF).toByte() }
        val bigFid = v.addFile(ByteArrayInputStream(big), "movie.mp4", "video/mp4", null)

        // อ่านเฉพาะช่วงท้ายก้อนที่ 2 → ก้อนที่ 3 โดยไม่ดาวน์โหลดก้อนที่ 1
        store.randomBytesRead = 0L
        v.openReader(bigFid).use { r ->
            assertEquals(big.size.toLong(), r.size)
            val off = 2L * Vault.CHUNK - 100
            val slice = ByteArray(500)
            var got = 0
            while (got < slice.size) {
                val n = r.readAt(off + got, slice, got, slice.size - got)
                assertTrue(n > 0)
                got += n
            }
            assertArrayEquals(big.copyOfRange(off.toInt(), off.toInt() + slice.size), slice)
        }
        assertTrue("random-access seek should read fewer bytes than entire blob", store.randomBytesRead < big.size)

        // ทดสอบภาพย่อ + แก้ไฟล์ + โฟลเดอร์ + ลบ
        val thumb = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3, 4)
        v.saveThumb(bigFid, thumb)
        assertArrayEquals(thumb, v.readThumb(bigFid))

        val dirId = v.createFolder("Docs", null)
        val noteFid = v.addBytes("hello cloud".toByteArray(), "note.txt", dirId)
        val replacedFid = v.replaceBytes(noteFid, "updated cloud".toByteArray())
        assertEquals("updated cloud", String(v.readBytes(replacedFid)))

        // ทดสอบส่งออกและนำเข้า .bsx ไปยังตู้อีกใบบนคลาวด์ (ต้องใช้ scratchDir บนเครื่อง ไม่เขียน .in.tmp ขึ้นคลาวด์)
        val bsx = ByteArrayOutputStream()
        v.exportShare(replacedFid, bsx, "share-pw")
        val destStore = MemoryRemoteStore("saf|mock|cloud2")
        val vDest = Vault(destStore, null).apply { scratchDir = scratch }
        vDest.create("dest-pass-1234", useKeyfile = false)
        val importedFid = vDest.importShare(ByteArrayInputStream(bsx.toByteArray()), "note.bsx", "share-pw", null)
        assertEquals("updated cloud", String(vDest.readBytes(importedFid)))
        assertTrue(destStore.files.keys.none { it.endsWith(".in.tmp") })

        // ล็อคแล้วเปิดใหม่จาก Vault instance ใหม่
        v.lock()
        val v2 = Vault(store, null).apply { scratchDir = scratch }
        v2.unlock("cloud-pass-1234")
        assertEquals(2, v2.files().size)
        assertEquals("updated cloud", String(v2.readBytes(replacedFid)))
        assertArrayEquals(thumb, v2.readThumb(bigFid))

        // เพิ่มอีกไฟล์แล้วลบ + สำรองลงโฟลเดอร์ในเครื่อง
        val tempFid = v2.addBytes("temp".toByteArray(), "tmp.txt", dirId)
        assertEquals(3, v2.files().size)
        assertEquals(listOf(tempFid), v2.deleteMany(listOf(tempFid), emptyList()))
        assertEquals(2, v2.files().size)

        val backupParent = File(scratch, "local-backup").apply { mkdirs() }
        val backedDir = v2.backup(backupParent)
        val backed = Vault(backedDir, null)
        backed.unlock("cloud-pass-1234")
        assertEquals(2, backed.files().size)
        assertEquals("updated cloud", String(backed.readBytes(replacedFid)))
    }

    @Test fun remoteStoreChangePasswordCrashRecoveryAndLockout() {
        val cfg = tmp()
        val store = MemoryRemoteStore("saf|mock|rekey")
        val v = Vault(store, null)
        v.create("old-pass-1234", useKeyfile = false)
        val fid = v.addBytes("secret payload".toByteArray(), "s.txt", null)

        // เปลี่ยนรหัสบน remote store (ต้องไม่พึ่ง rename ทับไฟล์เดิม)
        v.changePassword("old-pass-1234", "new-pass-5678")
        assertFalse(store.exists("index.enc.next"))
        v.lock()

        try { v.unlock("old-pass-1234"); fail() } catch (_: WrongPassword) {}
        v.unlock("new-pass-5678")
        assertEquals("secret payload", String(v.readBytes(fid)))

        // จำลองไฟดับระหว่าง rekey: index.enc ยังเป็นฉบับเก่า แต่ vault.json + index.enc.next เป็นฉบับใหม่แล้ว
        val goodIdx = store.readBytes("index.enc")
        store.writeAtomic("index.enc.next", goodIdx)
        store.writeAtomic("index.enc", "BSI1".toByteArray() + ByteArray(64))
        v.lock()

        val v2 = Vault(store, null)
        v2.unlock("new-pass-5678")
        assertFalse(store.exists("index.enc.next"))
        assertEquals("secret payload", String(v2.readBytes(fid)))

        // Lockout บน remote vault ต้องทำงานได้โดยเก็บไฟล์ไว้เฉพาะใน configDir
        val lo = Lockout(v2, cfg)
        val st = lo.failed()
        assertEquals(1L, st.fails)
        assertEquals(1L, lo.load().fails)
        lo.succeeded()
        assertEquals(0L, lo.load().fails)
    }

    @Test fun remoteEncryptedThumbCacheWorksWithoutPlaintextOnDisk() {
        val cacheDir = tmp()
        val store = MemoryRemoteStore("saf|mock|rthumb")
        val v = Vault(store, null).apply { thumbCacheDir = cacheDir }
        v.create("thumb-pass-1234", useKeyfile = false)
        val fid1 = v.addBytes("video-bytes".toByteArray(), "clip1.mp4", null)
        val fid2 = v.addBytes("video-bytes-2".toByteArray(), "clip2.mp4", null)
        val jpeg1 = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte()) + "PLAINTEXT_THUMB_ONE".toByteArray()
        val jpeg2 = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte()) + "PLAINTEXT_THUMB_TWO".toByteArray()

        // กรณี 1: .bst อยู่บนคลาวด์ → readThumb ดาวน์โหลดแล้วเก็บเฉพาะ ciphertext ลงแคชในเครื่อง
        v.saveThumb(fid1, jpeg1)
        assertArrayEquals(jpeg1, v.readThumb(fid1))
        assertTrue(v.hasCachedThumb(fid1))

        // ตรวจว่าไฟล์บนดิสก์ไม่มี plaintext JPEG และขึ้นต้นด้วย BST1 (เข้ารหัส AES-256-GCM)
        val cachedFiles = cacheDir.walkTopDown().filter { it.isFile && it.name.endsWith(".enc") }.toList()
        assertEquals(1, cachedFiles.size)
        val onDisk = cachedFiles[0].readBytes()
        assertEquals("BST1", String(onDisk.copyOfRange(0, 4), Charsets.US_ASCII))
        assertFalse(String(onDisk, Charsets.ISO_8859_1).contains("PLAINTEXT_THUMB_ONE"))

        // กรณี 2: cacheLocalThumb (สร้างภาพย่อจากวิดีโอโดยไม่อัปโหลดกลับคลาวด์)
        v.cacheLocalThumb(fid2, jpeg2)
        assertFalse(store.exists("files/$fid2.bst"))
        assertTrue(v.hasCachedThumb(fid2))

        // ลบ .bst ของ fid1 ออกจาก remote store แล้วเปิดตู้ใหม่ → ต้องอ่านได้จากแคชเข้ารหัสในเครื่องทันที (0 network)
        store.delete("files/$fid1.bst", secure = false)
        v.lock()
        val v2 = Vault(store, null).apply { thumbCacheDir = cacheDir }
        v2.unlock("thumb-pass-1234")
        v2.warmThumbCacheIndex()
        assertTrue(v2.hasCachedThumb(fid1))
        assertTrue(v2.hasCachedThumb(fid2))
        assertArrayEquals(jpeg1, v2.readThumb(fid1))
        assertArrayEquals(jpeg2, v2.readThumb(fid2))

        // evict + clearThumbCache ต้องลบไฟล์แคชออกหมด
        v2.evictCachedThumb(fid1)
        assertFalse(v2.hasCachedThumb(fid1))
        assertNull(v2.readThumb(fid1))

        Vault.clearThumbCache(cacheDir)
        assertEquals(0, cacheDir.walkTopDown().count { it.isFile })
    }
}


