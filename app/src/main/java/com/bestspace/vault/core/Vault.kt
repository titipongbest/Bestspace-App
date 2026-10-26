package com.bestspace.vault.core

import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.RandomAccessFile
import java.util.UUID

open class VaultException(msg: String) : Exception(msg)
class WrongPassword : VaultException("รหัสผ่านไม่ถูกต้อง")
class CorruptData(msg: String) : VaultException(msg)
class KeyfileMissing(val fp: String) : VaultException("ไม่พบไฟล์กุญแจของตู้นี้ (ลายนิ้วมือ $fp)")
class RemoteRekey : VaultException("ตู้นี้ถูกเปลี่ยนรหัสผ่านจากเครื่องอื่นระหว่างที่เปิดอยู่ – ล็อคแล้วเปิดใหม่ด้วยรหัสใหม่")

/**
 * ตู้ BestSpace – รูปแบบไฟล์เดียวกับแอปคอม (bestspace_core.py) ทุกประการ
 *   vault.json   kdf (scrypt) + master key ที่ห่อด้วยรหัสผ่าน (+ไฟล์กุญแจ)
 *   index.enc    "BSI1" + nonce + AES-GCM(master, JSON ดัชนี)
 *   files/<id>.bsf  เนื้อไฟล์ เข้ารหัสทีละก้อน 1 MiB    files/<id>.bst  ภาพย่อ
 */
class Vault(val root: File, private val keyDir: File?) {
    companion object {
        val FILE_MAGIC = "BSF1".toByteArray()
        val INDEX_MAGIC = "BSI1".toByteArray()
        val THUMB_MAGIC = "BST1".toByteArray()
        const val CHUNK = 1024 * 1024
        const val TAG = 16
        const val KEYFILE_MAGIC = "BESTSPACE-KEY-v1"
        private val AAD_MASTER = "bestspace-master-v1".toByteArray()
        private val AAD_INDEX = "bestspace-index-v1".toByteArray()
        private val AAD_FKEY = "bestspace-fkey-v1".toByteArray()
        const val TOMBSTONE_KEEP = 20000

        fun keyfileFp(secret: ByteArray): String =
            Crypto.hex(Crypto.sha256("bestspace-keyfile-fp".toByteArray(), secret)).substring(0, 16)

        fun readKeyfileText(text: String): ByteArray? {
            val lines = text.lines().map { it.trim() }.filter { it.isNotEmpty() && !it.startsWith("#") }
            if (lines.size < 2 || lines[0] != KEYFILE_MAGIC) return null
            return try { Crypto.unb64(lines[1]).takeIf { it.size == 32 } } catch (e: Exception) { null }
        }

        fun keyfileText(secret: ByteArray): String =
            "$KEYFILE_MAGIC\n${Crypto.b64(secret)}\n# fingerprint ${keyfileFp(secret)}\n" +
                "# อย่าเก็บไฟล์นี้ไว้ที่เดียวกับโฟลเดอร์ .bestspace หรือไฟล์สำรองของตู้\n"

        /** รวมดัชนี 2 ชุด – ตรงกับ merge_index ของแอปคอม */
        fun mergeIndex(mine: MutableMap<String, Any?>, other: MutableMap<String, Any?>): Pair<MutableMap<String, Any?>, Int> {
            val tomb = LinkedHashMap<String, Any?>(other["tombstones"].asMap())
            for ((k, t) in mine["tombstones"].asMap()) tomb[k] = maxOf(t.asLong(), tomb[k].asLong())
            val files = LinkedHashMap<String, Any?>(other["files"].asMap()).apply { putAll(mine["files"].asMap()) }
            val dirs = LinkedHashMap<String, Any?>(other["folders"].asMap()).apply { putAll(mine["folders"].asMap()) }
            files.keys.removeAll(tomb.keys); dirs.keys.removeAll(tomb.keys)
            val gained = (files.keys - mine["files"].asMap().keys).size + (dirs.keys - mine["folders"].asMap().keys).size
            val tombOut = if (tomb.size > TOMBSTONE_KEEP)
                LinkedHashMap(tomb.entries.sortedByDescending { it.value.asLong() }.take(TOMBSTONE_KEEP).associate { it.key to it.value })
            else tomb
            val out = LinkedHashMap(mine)
            out["files"] = files; out["folders"] = dirs; out["tombstones"] = tombOut
            return out to gained
        }

        private fun aadChunk(fid: ByteArray, idx: Int, final: Boolean): ByteArray =
            FILE_MAGIC + fid + Crypto.be32(idx) + byteArrayOf(if (final) 1 else 0)

        fun newId(): ByteArray {
            val u = UUID.randomUUID()
            val b = java.nio.ByteBuffer.allocate(16)
            b.putLong(u.mostSignificantBits); b.putLong(u.leastSignificantBits)
            return b.array()
        }
    }

    val filesDir = File(root, "files")
    private val metaFile = File(root, "vault.json")
    private val indexFile = File(root, "index.enc")
    private var master: ByteArray? = null
    var index: MutableMap<String, Any?>? = null
        private set
    private var diskSig: String? = null
    var externalMerges = 0
        private set

    val isUnlocked get() = master != null
    fun exists() = metaFile.exists()
    fun meta(): MutableMap<String, Any?> = Json.obj(metaFile.readText())
    fun needsKeyfile(): Boolean = try { meta().containsKey("keyfile") } catch (e: Exception) { false }

    private fun need(): ByteArray = master ?: throw VaultException("ตู้ถูกล็อคอยู่")

    // ------------------------------------------------------------------ ไฟล์กุญแจ
    private fun findKeyfile(fp: String): ByteArray? {
        val dir = keyDir ?: return null
        val cands = dir.listFiles { f -> f.name.startsWith("bestspace") && f.name.endsWith(".key") }?.sortedBy { it.name } ?: return null
        for (f in cands) {
            val sec = try { readKeyfileText(f.readText()) } catch (e: Exception) { null } ?: continue
            if (keyfileFp(sec) == fp) return sec
        }
        return null
    }

    /** ติดตั้งไฟล์กุญแจ (ไม่ทับกุญแจอื่น) คืนไฟล์ที่ใช้ */
    fun installKeyfile(secret: ByteArray): File {
        val dir = keyDir ?: throw VaultException("ไม่มีที่เก็บไฟล์กุญแจ")
        dir.mkdirs()
        val fp = keyfileFp(secret)
        findKeyfile(fp)?.let { existing ->
            dir.listFiles()?.firstOrNull { f -> f.name.endsWith(".key") && readKeyfileText(f.readText())?.contentEquals(existing) == true }?.let { return it }
        }
        val main = File(dir, "bestspace.key")
        val target = if (!main.exists()) main else File(dir, "bestspace-$fp.key")
        atomicWrite(target, keyfileText(secret).toByteArray())
        return target
    }

    fun keyfileFor(): File? {
        val fp = meta()["keyfile"].asMap()["fp"].asStr() ?: return null
        return keyDir?.listFiles()?.firstOrNull { f -> f.name.endsWith(".key") &&
            (try { readKeyfileText(f.readText()) } catch (e: Exception) { null })?.let { keyfileFp(it) == fp } == true }
    }

    private fun secretFor(meta: Map<String, Any?>): ByteArray? {
        val kf = meta["keyfile"] ?: return null
        val fp = kf.asMap()["fp"].asStr() ?: ""
        return findKeyfile(fp) ?: throw KeyfileMissing(fp)
    }

    private fun mixKeyfile(kek: ByteArray, secret: ByteArray?): ByteArray {
        if (secret == null) return kek
        val out = Crypto.hkdf(kek + secret, "bestspace-keyfile-v1".toByteArray(), "kek".toByteArray(), 32)
        Crypto.wipe(kek)
        return out
    }

    // ------------------------------------------------------------------ KDF
    private fun deriveKey(password: String, salt: ByteArray, kdf: Map<String, Any?>, progress: ((Float) -> Unit)?): ByteArray {
        val n = kdf["n"].asLong().toInt(); val r = kdf["r"].asLong().toInt(); val p = kdf["p"].asLong().toInt()
        if (kdf["name"] != "scrypt" || n < (1 shl 14) || n > (1 shl 20) || n and (n - 1) != 0) throw CorruptData("พารามิเตอร์ KDF ไม่ถูกต้อง")
        if (r !in 1..16 || p !in 1..4 || salt.size < 16) throw CorruptData("พารามิเตอร์ KDF ไม่ถูกต้อง")
        if (128L * n * r > 512L * 1024 * 1024) throw CorruptData("พารามิเตอร์ KDF ใช้หน่วยความจำมากเกินไป")
        return Crypto.scrypt(password.toByteArray(Charsets.UTF_8), salt, n, r, p, 32, progress)
    }

    private fun writeMeta(password: String, master: ByteArray, secret: ByteArray?, progress: ((Float) -> Unit)?) {
        val salt = Crypto.random(16)
        val kdf = linkedMapOf<String, Any?>("name" to "scrypt", "n" to 131072L, "r" to 8L, "p" to 1L)
        val kek = mixKeyfile(deriveKey(password, salt, kdf, progress), secret)
        val nonce = Crypto.random(12)
        val ct = Crypto.gcmEncrypt(kek, nonce, master, AAD_MASTER)
        Crypto.wipe(kek)
        kdf["salt"] = Crypto.b64(salt)
        val meta = linkedMapOf<String, Any?>("app" to "BestSpace", "version" to 1L, "kdf" to kdf,
            "master" to linkedMapOf("nonce" to Crypto.b64(nonce), "ct" to Crypto.b64(ct)))
        if (secret != null) meta["keyfile"] = linkedMapOf("fp" to keyfileFp(secret))
        atomicWrite(metaFile, Json.write(meta).toByteArray())
    }

    // ------------------------------------------------------------------ สร้าง / ปลดล็อค / ล็อค
    /** คืนไฟล์กุญแจถ้าเพิ่งสร้างใหม่ (ต้องให้ผู้ใช้สำรอง) */
    fun create(password: String, useKeyfile: Boolean, progress: ((Float) -> Unit)? = null): File? {
        if (exists()) throw VaultException("มีตู้อยู่แล้ว")
        root.mkdirs(); filesDir.mkdirs()
        var secret: ByteArray? = null
        var newKey: File? = null
        if (useKeyfile) {
            val main = keyDir?.let { File(it, "bestspace.key") }
            secret = main?.takeIf { it.exists() }?.let { readKeyfileText(it.readText()) }
            if (secret == null) { secret = Crypto.random(32); newKey = installKeyfile(secret) }
        }
        val m = Crypto.random(32)
        writeMeta(password, m, secret, progress)
        master = m
        index = linkedMapOf("version" to 1L, "files" to linkedMapOf<String, Any?>(), "folders" to linkedMapOf<String, Any?>())
        saveIndex()
        return newKey
    }

    private fun unwrapMaster(password: String, progress: ((Float) -> Unit)?): ByteArray {
        val meta = meta()
        val kdf = meta["kdf"].asMap()
        val secret = secretFor(meta)                  // ไม่มีกุญแจ = หยุดก่อนเสียเวลา scrypt
        val kek = mixKeyfile(deriveKey(password, Crypto.unb64(kdf["salt"].asStr() ?: ""), kdf, progress), secret)
        try {
            val m = meta["master"].asMap()
            return Crypto.gcmDecrypt(kek, Crypto.unb64(m["nonce"].asStr()!!), Crypto.unb64(m["ct"].asStr()!!), AAD_MASTER)
        } catch (e: Crypto.BadTag) {
            throw WrongPassword()
        } finally {
            Crypto.wipe(kek)
        }
    }

    fun unlock(password: String, progress: ((Float) -> Unit)? = null) {
        master = unwrapMaster(password, progress)
        try { loadIndex() } catch (e: Exception) { lock(); throw e }
    }

    @Synchronized fun lock() {
        Crypto.wipe(master)
        master = null
        index = null
        diskSig = null
    }

    // ------------------------------------------------------------------ ดัชนี
    private fun sealIndex(idx: Map<String, Any?>, m: ByteArray): ByteArray {
        val nonce = Crypto.random(12)
        return INDEX_MAGIC + nonce + Crypto.gcmEncrypt(m, nonce, Json.write(idx).toByteArray(Charsets.UTF_8), AAD_INDEX)
    }

    private fun openIndex(raw: ByteArray): MutableMap<String, Any?> {
        if (raw.size < 32 || !raw.copyOfRange(0, 4).contentEquals(INDEX_MAGIC)) throw CorruptData("index เสียหาย")
        val pt = try {
            Crypto.gcmDecrypt(need(), raw.copyOfRange(4, 16), raw.copyOfRange(16, raw.size), AAD_INDEX)
        } catch (e: Crypto.BadTag) { throw CorruptData("index ถูกแก้ไขหรือเสียหาย") }
        return Json.obj(String(pt, Charsets.UTF_8))
    }

    private fun sig(b: ByteArray) = Crypto.hex(Crypto.sha256(b))

    private fun loadIndex() {
        val nxt = File(root, "index.enc.next")
        diskSig = null
        try {
            val raw = indexFile.readBytes()
            index = openIndex(raw); diskSig = sig(raw)
            if (nxt.exists()) nxt.delete()
        } catch (e: CorruptData) {
            if (!nxt.exists()) throw e
            val raw = nxt.readBytes()
            index = openIndex(raw)                    // ไฟดับระหว่างเปลี่ยนรหัสจากเครื่องอื่น → กู้ต่อ
            nxt.renameTo(indexFile); diskSig = sig(raw)
        }
        index!!.getOrPut("folders") { linkedMapOf<String, Any?>() }
        migrateKeys()
    }

    /** ถ้าเครื่องอื่นบันทึก index.enc ไว้ (ผ่าน Syncthing/คลาวด์) → รวมเข้ามา คืนจำนวนรายการที่ได้เพิ่ม */
    fun syncFromDisk(): Int {
        need()
        if (!indexFile.exists()) return 0
        val cur = indexFile.readBytes()
        if (diskSig == null || sig(cur) == diskSig) return 0
        val other = try { openIndex(cur) } catch (e: CorruptData) { throw RemoteRekey() }
        val (merged, gained) = mergeIndex(index!!, other)
        index = merged; diskSig = sig(cur); externalMerges++
        return gained
    }

    @Synchronized
    fun saveIndex() {
        val m = need()
        syncFromDisk()
        val data = sealIndex(index!!, m)
        atomicWrite(indexFile, data)
        diskSig = sig(data)
    }

    @Synchronized fun files(): MutableMap<String, Any?> { need(); return index!!["files"].asMap().also { if (index!!["files"] == null) index!!["files"] = it } }
    @Synchronized fun folders(): MutableMap<String, Any?> { need(); return index!!["folders"].asMap().also { if (index!!["folders"] == null) index!!["folders"] = it } }
    @Synchronized fun entry(fid: String): MutableMap<String, Any?> = files()[fid]?.asMap() ?: throw VaultException("ไม่พบไฟล์")

    @Synchronized fun parentOf(id: String): String? {
        val dirs = folders()
        val p = if (dirs.containsKey(id)) dirs[id].asMap()["parent"].asStr() else files()[id].asMap()["folder"].asStr()
        return if (p != null && dirs.containsKey(p)) p else null
    }

    @Synchronized fun createFolder(name: String, parent: String?): String {
        val n = name.trim()
        if (n.isEmpty() || n.length > 200) throw VaultException("ชื่อโฟลเดอร์ไม่ถูกต้อง")
        if (folders().any { (d, f) -> parentOf(d) == parent && f.asMap()["name"].asStr()?.lowercase() == n.lowercase() })
            throw VaultException("มีโฟลเดอร์ชื่อ \"$n\" อยู่แล้ว")
        val did = "dir-" + Crypto.hex(Crypto.random(8))
        folders()[did] = linkedMapOf("name" to n, "parent" to parent, "created" to System.currentTimeMillis() / 1000.0)
        saveIndex()
        return did
    }

    // ------------------------------------------------------------------ คีย์ไฟล์ (ห่อด้วย master)
    private fun wrapKey(m: ByteArray, fid: String, fkey: ByteArray): String {
        val nonce = Crypto.random(12)
        return Crypto.b64(nonce + Crypto.gcmEncrypt(m, nonce, fkey, AAD_FKEY + Crypto.unhex(fid)))
    }

    private fun unwrapKey(m: ByteArray, fid: String, wkey: String): ByteArray {
        val raw = Crypto.unb64(wkey)
        return try { Crypto.gcmDecrypt(m, raw.copyOfRange(0, 12), raw.copyOfRange(12, raw.size), AAD_FKEY + Crypto.unhex(fid)) }
        catch (e: Crypto.BadTag) { throw CorruptData("คีย์ของไฟล์เสียหาย") }
    }

    /** คีย์ของไฟล์ – ผู้เรียกควร Crypto.wipe() หลังใช้ */
    @Synchronized fun fileKey(fid: String): ByteArray {
        val e = entry(fid)
        e["wkey"].asStr()?.let { return unwrapKey(need(), fid, it) }
        return Crypto.unb64(e["key"].asStr() ?: throw CorruptData("ไม่มีคีย์ของไฟล์"))   // ตู้รุ่นเก่า
    }

    private fun migrateKeys() {
        val m = need()
        var changed = false
        for ((fid, ev) in files()) {
            val e = ev.asMap()
            val k = e["key"].asStr()
            if (k != null && !e.containsKey("wkey")) {
                val raw = Crypto.unb64(k)
                e["wkey"] = wrapKey(m, fid, raw); Crypto.wipe(raw); e.remove("key"); changed = true
            }
        }
        if (changed) saveIndex()
    }

    // ------------------------------------------------------------------ ไฟล์
    fun blob(fid: String) = File(filesDir, "$fid.bsf")
    fun thumbFile(fid: String) = File(filesDir, "$fid.bst")

    /** เข้ารหัสจาก InputStream (ไม่รู้ขนาดล่วงหน้าก็ได้) → id ของไฟล์ใหม่ */
    fun addFile(input: InputStream, name: String, mime: String?, folder: String?,
                progress: ((Long) -> Unit)? = null): String {
        val m = need()
        val fidB = newId()
        val fid = Crypto.hex(fidB)
        val fkey = Crypto.random(32)
        filesDir.mkdirs()
        val tmp = File(filesDir, "$fid.tmp")
        var size = 0L
        try {
            FileOutputStream(tmp).use { out ->
                val prefix = Crypto.random(8)
                out.write(FILE_MAGIC); out.write(prefix)
                var cur = readFully(input, CHUNK)
                var idx = 0
                while (true) {
                    val nxt = readFully(input, CHUNK)
                    val final = nxt.isEmpty()
                    val ct = Crypto.gcmEncrypt(fkey, prefix + Crypto.be32(idx), cur, aadChunk(fidB, idx, final))
                    out.write(Crypto.be32(ct.size)); out.write(ct)
                    size += cur.size
                    progress?.invoke(size)
                    Crypto.wipe(cur)
                    if (final) break
                    cur = nxt; idx++
                }
                out.fd.sync()
            }
            if (!tmp.renameTo(blob(fid))) throw VaultException("บันทึกไฟล์ไม่สำเร็จ")
        } catch (e: Exception) {
            tmp.delete(); Crypto.wipe(fkey); throw e
        }
        synchronized(this) {
            files()[fid] = linkedMapOf("name" to cleanName(name), "size" to size,
                "mime" to (mime ?: "application/octet-stream"), "added" to System.currentTimeMillis() / 1000.0,
                "wkey" to wrapKey(m, fid, fkey), "folder" to folder?.takeIf { folders().containsKey(it) })
            Crypto.wipe(fkey)
            saveIndex()
        }
        return fid
    }

    private fun readFully(input: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var got = 0
        while (got < n) {
            val r = input.read(buf, got, n - got)
            if (r < 0) break
            got += r
        }
        return if (got == n) buf else buf.copyOf(got).also { Crypto.wipe(buf) }
    }

    fun openReader(fid: String): DecryptedReader {
        val e = entry(fid)
        val k = fileKey(fid)
        try { return DecryptedReader(blob(fid), k, Crypto.unhex(fid), e["size"].asLong()) } finally { Crypto.wipe(k) }
    }

    fun readThumb(fid: String): ByteArray? {
        val f = thumbFile(fid)
        if (!f.exists()) return null
        val raw = f.readBytes()
        if (raw.size < 32 || !raw.copyOfRange(0, 4).contentEquals(THUMB_MAGIC)) return null
        val k = fileKey(fid)
        return try { Crypto.gcmDecrypt(k, raw.copyOfRange(4, 16), raw.copyOfRange(16, raw.size), THUMB_MAGIC + Crypto.unhex(fid)) }
        catch (e: Crypto.BadTag) { null } finally { Crypto.wipe(k) }
    }

    fun saveThumb(fid: String, jpeg: ByteArray) {
        val k = fileKey(fid)
        val nonce = Crypto.random(12)
        val ct = try { Crypto.gcmEncrypt(k, nonce, jpeg, THUMB_MAGIC + Crypto.unhex(fid)) } finally { Crypto.wipe(k) }
        atomicWrite(thumbFile(fid), THUMB_MAGIC + nonce + ct)
    }

    @Synchronized fun deleteMany(fids: Collection<String>) {
        need()
        val now = System.currentTimeMillis() / 1000
        val tomb = index!!.getOrPut("tombstones") { linkedMapOf<String, Any?>() }.asMap()
        val gone = fids.filter { files().containsKey(it) }
        for (fid in gone) { files().remove(fid); tomb[fid] = now }
        saveIndex()
        for (fid in gone) { secureDelete(blob(fid)); secureDelete(thumbFile(fid)) }
    }

    // ------------------------------------------------------------------ ยูทิลิตี้
    private fun atomicWrite(f: File, data: ByteArray) {
        val tmp = File(f.parentFile, f.name + ".tmp")
        FileOutputStream(tmp).use { it.write(data); it.fd.sync() }
        if (!tmp.renameTo(f)) { f.delete(); if (!tmp.renameTo(f)) throw VaultException("บันทึก ${f.name} ไม่สำเร็จ") }
    }

    fun secureDelete(f: File) {
        if (!f.exists()) return
        try {
            RandomAccessFile(f, "rw").use { raf ->
                var left = raf.length()
                val buf = ByteArray(CHUNK)
                while (left > 0) {
                    val n = minOf(left, CHUNK.toLong()).toInt()
                    java.security.SecureRandom().nextBytes(buf)
                    raf.write(buf, 0, n); left -= n
                }
                raf.fd.sync()
                raf.setLength(0)
            }
        } catch (_: Exception) {
        } finally {
            f.delete()
        }
    }

    fun cleanName(n: String): String {
        val base = n.replace('\\', '/').substringAfterLast('/')
        val c = base.filter { it.code >= 32 && it !in "<>:\"|?*" }.trim(' ', '.')
        return c.take(255).ifEmpty { "file" }
    }
}

/** อ่านไฟล์ในตู้แบบสุ่มตำแหน่งได้ ถอดรหัสทีละก้อนในหน่วยความจำ (ใช้กับรูป/วิดีโอ – ไม่ทิ้งไฟล์ถอดรหัส) */
class DecryptedReader(file: File, key: ByteArray, private val fid: ByteArray, val size: Long) : AutoCloseable {
    private val raf = RandomAccessFile(file, "r")
    private val key = key.copyOf()
    private val prefix: ByteArray
    private val nChunks: Long = maxOf(1L, (size + Vault.CHUNK - 1) / Vault.CHUNK)
    private var ci = -1L
    private var cd = ByteArray(0)
    var pos = 0L

    init {
        val hdr = ByteArray(12)
        raf.readFully(hdr)
        if (!hdr.copyOfRange(0, 4).contentEquals(Vault.FILE_MAGIC)) { raf.close(); throw CorruptData("ไม่ใช่ไฟล์ BestSpace") }
        prefix = hdr.copyOfRange(4, 12)
    }

    @Synchronized
    private fun chunk(i: Long): ByteArray {
        if (i == ci) return cd
        val want = (minOf(Vault.CHUNK.toLong(), size - i * Vault.CHUNK) + Vault.TAG).toInt()
        raf.seek(12 + i * (4 + Vault.CHUNK + Vault.TAG))
        val len = raf.readInt()
        if (len != want) throw CorruptData("ไฟล์ถูกตัดหรือเสียหาย")
        val ct = ByteArray(want)
        raf.readFully(ct)
        val final = i == nChunks - 1
        val aad = Vault.FILE_MAGIC + fid + Crypto.be32(i.toInt()) + byteArrayOf(if (final) 1 else 0)
        val pt = try { Crypto.gcmDecrypt(key, prefix + Crypto.be32(i.toInt()), ct, aad) }
        catch (e: Crypto.BadTag) { throw CorruptData("ตรวจสอบความถูกต้องไม่ผ่าน (ไฟล์ถูกแก้ไขหรือเสียหาย)") }
        Crypto.wipe(cd)
        ci = i; cd = pt
        return pt
    }

    /** อ่านที่ตำแหน่ง position (ไม่ขยับ pos) – ใช้กับ MediaDataSource */
    @Synchronized
    fun readAt(position: Long, buf: ByteArray, off: Int, len: Int): Int {
        if (position >= size) return -1
        var got = 0
        var p = position
        while (got < len && p < size) {
            val i = p / Vault.CHUNK
            val o = (p % Vault.CHUNK).toInt()
            val d = chunk(i)
            val n = minOf(len - got, d.size - o)
            System.arraycopy(d, o, buf, off + got, n)
            got += n; p += n
        }
        return got
    }

    fun asInputStream(): InputStream = object : InputStream() {
        override fun read(): Int {
            val b = ByteArray(1)
            return if (read(b, 0, 1) <= 0) -1 else b[0].toInt() and 0xff
        }
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            val n = readAt(pos, b, off, len)
            if (n > 0) pos += n
            return n
        }
        override fun skip(n: Long): Long { val s = minOf(n, size - pos).coerceAtLeast(0); pos += s; return s }
        override fun available(): Int = minOf(Int.MAX_VALUE.toLong(), size - pos).toInt()
        override fun markSupported() = true
        private var markPos = 0L
        override fun mark(readlimit: Int) { markPos = pos }
        override fun reset() { pos = markPos }
        override fun close() {}
    }

    override fun close() {
        Crypto.wipe(cd); Crypto.wipe(key)
        raf.close()
    }
}
