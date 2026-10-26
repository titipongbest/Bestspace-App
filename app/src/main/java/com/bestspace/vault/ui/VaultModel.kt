package com.bestspace.vault.ui

import android.app.Application
import android.graphics.Bitmap
import android.net.Uri
import android.provider.OpenableColumns
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.documentfile.provider.DocumentFile
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.bestspace.vault.core.Crypto
import com.bestspace.vault.core.Json
import com.bestspace.vault.core.KeyfileMissing
import com.bestspace.vault.core.Vault
import com.bestspace.vault.core.VaultException
import com.bestspace.vault.core.WrongPassword
import com.bestspace.vault.core.asLong
import com.bestspace.vault.core.asMap
import com.bestspace.vault.core.asStr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import java.io.File
import java.util.zip.Deflater
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

sealed interface Screen {
    data object Setup : Screen
    data object Unlock : Screen
    data object Gallery : Screen
    data class Viewer(val fids: List<String>, val start: Int) : Screen
}

data class Item(
    val id: String, val name: String, val folder: Boolean,
    val kind: Kind = Kind.OTHER, val mime: String? = null, val size: Long = 0, val added: Double = 0.0,
)

class Thumb(val image: ImageBitmap, val duration: Double?)

class VaultModel(app: Application) : AndroidViewModel(app) {
    val root = File(app.filesDir, ".bestspace")
    private val keyDir = File(app.filesDir, "keys")
    val vault = Vault(root, keyDir)
    private val lockout = Lockout(File(app.noBackupFilesDir, "lockout.json"))

    var screen by mutableStateOf<Screen>(if (vault.exists()) Screen.Unlock else Screen.Setup)
    var busy by mutableStateOf<String?>(null)
    var progress by mutableFloatStateOf(-1f)
    var error by mutableStateOf<String?>(null)
    var notice by mutableStateOf<String?>(null)
    var keyfileMissing by mutableStateOf(false)
    var askBackupKey by mutableStateOf(false)
    var folder by mutableStateOf<String?>(null)
    var version by mutableIntStateOf(0)        // เพิ่มเมื่อรายการเปลี่ยน → หน้าแกลเลอรีโหลดใหม่
    var waitUntil by mutableStateOf(0L)          // ล็อคชั่วคราวหลังใส่รหัสผิดหลายครั้ง (epoch ms)

    /** ระหว่างเปิดหน้าต่างเลือกไฟล์ของระบบ แอปจะ "หยุด" ชั่วคราว – ไม่ต้องล็อค */
    @Volatile var suppressLock = false
    @Volatile var lastTouch = System.currentTimeMillis()
    private var lockGen = 0

    // ภาพย่อเก็บในแรมเท่านั้น ล้างทุกครั้งที่ล็อค
    private val thumbs = object : LinkedHashMap<String, Thumb>(256, 0.75f, true) {
        override fun removeEldestEntry(e: MutableMap.MutableEntry<String, Thumb>?) = size > 400
    }
    private val thumbGate = Semaphore(3)
    private var work: Job? = null

    init { waitUntil = lockout.waitUntil() }

    // ------------------------------------------------------------------ ล็อค/ปลดล็อค
    fun lockNow(reason: String? = null) {
        pendingLockSet = false
        if (!vault.isUnlocked && screen !is Screen.Gallery && screen !is Screen.Viewer) return
        work?.cancel()
        lockGen++
        vault.lock()
        synchronized(thumbs) { thumbs.clear() }
        folder = null
        busy = null; progress = -1f
        screen = if (vault.exists()) Screen.Unlock else Screen.Setup
        notice = reason
        System.gc()
    }

    private var pendingLock: String? = null
    private var pendingLockSet = false

    /** ขอให้ล็อค – ถ้ามีงานค้าง (เช่นกำลังเข้ารหัสไฟล์) จะล็อคทันทีที่งานเสร็จ ไม่ให้ไฟล์ถูกตัดกลางคัน */
    fun requestLock(reason: String?) {
        if (busy != null && (vault.isUnlocked || screen is Screen.Gallery)) {
            pendingLock = reason; pendingLockSet = true
            return
        }
        lockNow(reason)
    }

    fun unlock(password: CharArray) {
        if (busy != null) return
        val now = System.currentTimeMillis()
        if (now < waitUntil) return
        run("กำลังปลดล็อค…", showProgress = true) {
            try {
                vault.unlock(String(password)) { p -> progress = p }
            } catch (e: WrongPassword) {
                waitUntil = lockout.fail()
                throw VaultException(lockout.message())
            } catch (e: KeyfileMissing) {
                keyfileMissing = true
                throw e
            } finally {
                java.util.Arrays.fill(password, '\u0000')
            }
            lockout.reset(); waitUntil = 0
            keyfileMissing = false
            withContext(Dispatchers.Main) {
                lastTouch = System.currentTimeMillis()
                folder = null; screen = Screen.Gallery; version++
            }
        }
    }

    fun create(password: CharArray, useKeyfile: Boolean) {
        run("กำลังสร้างตู้…", showProgress = true) {
            try { vault.create(String(password), useKeyfile) { p -> progress = p } }
            finally { java.util.Arrays.fill(password, '\u0000') }
            withContext(Dispatchers.Main) {
                lastTouch = System.currentTimeMillis()
                screen = Screen.Gallery; version++
                if (useKeyfile) askBackupKey = true
            }
        }
    }

    // ------------------------------------------------------------------ รายการ
    fun listing(): List<Item> = synchronized(vault) {
        if (!vault.isUnlocked) return emptyList()
        val dirs = vault.folders().mapNotNull { (id, v) ->
            if (vault.parentOf(id) != folder) null else Item(id, v.asMap()["name"].asStr() ?: "?", true)
        }.sortedBy { it.name.lowercase() }
        val files = vault.files().mapNotNull { (id, v) ->
            val e = v.asMap()
            if (vault.parentOf(id) != folder) return@mapNotNull null
            val name = e["name"].asStr() ?: "file"
            val mime = e["mime"].asStr()
            Item(id, name, false, kindOf(name, mime), mime, e["size"].asLong(), (e["added"] as? Number)?.toDouble() ?: 0.0)
        }.sortedByDescending { it.added }
        dirs + files
    }

    fun breadcrumb(): List<Pair<String?, String>> = synchronized(vault) {
        val out = ArrayList<Pair<String?, String>>()
        var cur = folder
        var guard = 0
        while (cur != null && guard++ < 64 && vault.isUnlocked) {
            out.add(0, cur to (vault.folders()[cur].asMap()["name"].asStr() ?: "?"))
            cur = vault.parentOf(cur)
        }
        out.add(0, null to "ตู้ของฉัน")
        out
    }

    fun openFolder(id: String?) { folder = id; version++ }

    fun up(): Boolean {
        val f = folder ?: return false
        folder = synchronized(vault) { if (vault.isUnlocked) vault.parentOf(f) else null }
        version++
        return true
    }

    suspend fun thumb(item: Item): Thumb? {
        synchronized(thumbs) { thumbs[item.id] }?.let { return it }
        if (item.kind != Kind.IMAGE && item.kind != Kind.VIDEO) return null
        val gen = lockGen
        return thumbGate.withPermit {
            withContext(Dispatchers.IO) {
                if (gen != lockGen) return@withContext null
                val r = try { Media.thumb(vault, item.id, item.name, item.mime) } catch (e: Exception) { null }
                    ?: return@withContext null
                val t = Thumb(r.first.asImageBitmap(), r.second)
                if (gen != lockGen) return@withContext null
                synchronized(thumbs) { thumbs[item.id] = t }
                t
            }
        }
    }

    suspend fun fullImage(fid: String, maxSide: Int): Bitmap? {
        val gen = lockGen
        return withContext(Dispatchers.IO) {
            if (gen != lockGen) null else try { Media.decodeImage(vault, fid, maxSide) } catch (e: Exception) { null }
        }
    }

    fun nameOf(fid: String): String = synchronized(vault) {
        if (!vault.isUnlocked) "" else vault.files()[fid].asMap()["name"].asStr() ?: ""
    }

    fun mimeOf(fid: String): String = synchronized(vault) {
        if (!vault.isUnlocked) "application/octet-stream" else vault.files()[fid].asMap()["mime"].asStr() ?: "application/octet-stream"
    }

    // ------------------------------------------------------------------ แก้ไข
    fun importUris(uris: List<Uri>) {
        if (uris.isEmpty()) return
        val target = folder
        val cr = getApplication<Application>().contentResolver
        run("กำลังเข้ารหัส…", showProgress = true) {
            var ok = 0
            val failed = ArrayList<String>()
            for ((i, u) in uris.withIndex()) {
                var name = "file"
                try {
                    cr.query(u, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                        if (c.moveToFirst()) c.getString(0)?.let { name = it }
                    }
                    val mime = cr.getType(u)
                    busy = "กำลังเข้ารหัส ${i + 1}/${uris.size}"
                    progress = i.toFloat() / uris.size
                    val input = cr.openInputStream(u) ?: throw VaultException("เปิดไฟล์ไม่ได้")
                    input.use { vault.addFile(it, name, mime, target) }
                    ok++
                } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    failed.add(name)
                }
            }
            withContext(Dispatchers.Main) {
                version++
                val fail = if (failed.isNotEmpty()) " • ไม่สำเร็จ ${failed.size}: ${failed.take(3).joinToString()}" else ""
                notice = "เพิ่มเข้าตู้แล้ว $ok ไฟล์$fail\nต้นฉบับยังอยู่ในเครื่อง – ลบจากแกลเลอรีเองถ้าไม่ต้องการ"
            }
        }
    }

    fun newFolder(name: String) {
        try { synchronized(vault) { vault.createFolder(name, folder) }; version++ }
        catch (e: Exception) { error = e.message }
    }

    fun delete(ids: Collection<String>) {
        run("กำลังลบ…") {
            val dirs = synchronized(vault) { ids.filter { vault.folders().containsKey(it) } }
            val files = ids.filter { it !in dirs }.toMutableList()
            if (dirs.isNotEmpty()) synchronized(vault) {
                // ลบโฟลเดอร์ = ลบทุกอย่างข้างใน
                val all = HashSet(dirs)
                var grew = true
                while (grew) {
                    grew = false
                    for (d in vault.folders().keys) if (d !in all && vault.parentOf(d) in all) { all.add(d); grew = true }
                }
                for ((fid, _) in vault.files()) if (vault.parentOf(fid) in all) files.add(fid)
                val now = System.currentTimeMillis() / 1000
                @Suppress("UNCHECKED_CAST")
                val tomb = vault.index!!.getOrPut("tombstones") { linkedMapOf<String, Any?>() } as MutableMap<String, Any?>
                for (d in all) { vault.folders().remove(d); tomb[d] = now }
            }
            vault.deleteMany(files)
            withContext(Dispatchers.Main) { version++ }
        }
    }

    // ------------------------------------------------------------------ ส่งออก (SAF)
    fun exportFile(fid: String, dest: Uri) {
        val cr = getApplication<Application>().contentResolver
        run("กำลังถอดรหัสไปยังไฟล์ปลายทาง…", showProgress = true) {
            vault.openReader(fid).use { r ->
                (cr.openOutputStream(dest, "w") ?: throw VaultException("เขียนไฟล์ไม่ได้")).use { out ->
                    val buf = ByteArray(Vault.CHUNK)
                    val ins = r.asInputStream()
                    while (true) {
                        val n = ins.read(buf, 0, buf.size)
                        if (n <= 0) break
                        out.write(buf, 0, n)
                        progress = if (r.size > 0) r.pos.toFloat() / r.size else 1f
                    }
                    Crypto.wipe(buf)
                }
            }
            withContext(Dispatchers.Main) { notice = "ส่งออกแล้ว (ไฟล์ปลายทางไม่ได้เข้ารหัส – ระวังการแชร์ต่อ)" }
        }
    }

    fun exportKeyfile(dest: Uri) {
        val cr = getApplication<Application>().contentResolver
        run("กำลังบันทึกไฟล์กุญแจ…") {
            val kf = vault.keyfileFor() ?: throw VaultException("ตู้นี้ไม่ได้ใช้ไฟล์กุญแจ")
            (cr.openOutputStream(dest, "w") ?: throw VaultException("เขียนไฟล์ไม่ได้")).use { it.write(kf.readBytes()) }
            withContext(Dispatchers.Main) { notice = "สำรองไฟล์กุญแจแล้ว – เก็บแยกจากไฟล์สำรองตู้ เช่น แฟลชไดรฟ์" }
        }
    }

    fun importKeyfile(src: Uri) {
        val cr = getApplication<Application>().contentResolver
        run("กำลังนำเข้าไฟล์กุญแจ…") {
            val bytes = (cr.openInputStream(src) ?: throw VaultException("เปิดไฟล์ไม่ได้")).use { s ->
                val b = ByteArray(8192); val n = s.read(b).coerceAtLeast(0); b.copyOf(n)
            }
            val secret = Vault.readKeyfileText(String(bytes, Charsets.UTF_8)) ?: throw VaultException("ไม่ใช่ไฟล์กุญแจ BestSpace")
            val need = try { vault.meta()["keyfile"].asMap()["fp"].asStr() } catch (e: Exception) { null }
            if (need != null && need != Vault.keyfileFp(secret)) throw VaultException("ไฟล์กุญแจนี้ไม่ใช่ของตู้นี้")
            vault.installKeyfile(secret)
            Crypto.wipe(secret)
            withContext(Dispatchers.Main) { keyfileMissing = false; notice = "นำเข้าไฟล์กุญแจแล้ว – ใส่รหัสผ่านเพื่อเปิดตู้" }
        }
    }

    /** สำรองตู้ทั้งตู้ (ยังเข้ารหัสอยู่) เป็น .zip – เปิดได้ทั้งในมือถือและบนคอม (แตก zip แล้วชี้ไปที่โฟลเดอร์) */
    fun exportBackup(dest: Uri) {
        val cr = getApplication<Application>().contentResolver
        run("กำลังสำรองตู้…", showProgress = true) {
            val list = ArrayList<Pair<String, File>>()
            list.add(".bestspace/vault.json" to File(root, "vault.json"))
            list.add(".bestspace/index.enc" to File(root, "index.enc"))
            vault.filesDir.listFiles()?.filter { it.name.endsWith(".bsf") || it.name.endsWith(".bst") }
                ?.forEach { list.add(".bestspace/files/${it.name}" to it) }
            val total = list.sumOf { it.second.length() }.coerceAtLeast(1)
            var done = 0L
            (cr.openOutputStream(dest, "w") ?: throw VaultException("เขียนไฟล์ไม่ได้")).use { os ->
                ZipOutputStream(os.buffered(1 shl 16)).use { z ->
                    z.setLevel(Deflater.NO_COMPRESSION)          // ข้อมูลเข้ารหัสแล้ว บีบอัดไม่ได้
                    for ((name, f) in list) {
                        if (!f.exists()) continue
                        z.putNextEntry(ZipEntry(name))
                        f.inputStream().use { it.copyTo(z, 1 shl 16) }
                        z.closeEntry()
                        done += f.length(); progress = done.toFloat() / total
                    }
                }
            }
            withContext(Dispatchers.Main) { notice = "สำรองตู้แล้ว (ไฟล์ยังเข้ารหัสอยู่ทั้งหมด)" }
        }
    }

    /** นำเข้าตู้จาก .zip (สำรองจากมือถือ หรือ zip โฟลเดอร์ .bestspace จากคอม) – ใช้ได้เมื่อยังไม่มีตู้ */
    fun importBackupZip(src: Uri) {
        val cr = getApplication<Application>().contentResolver
        run("กำลังนำเข้าตู้…") {
            val stage = prepareStage()
            (cr.openInputStream(src) ?: throw VaultException("เปิดไฟล์ไม่ได้")).use { ins ->
                ZipInputStream(ins.buffered(1 shl 16)).use { z ->
                    while (true) {
                        val e = z.nextEntry ?: break
                        if (e.isDirectory) continue
                        val rel = vaultRel(e.name) ?: continue        // รับเฉพาะชื่อไฟล์ของตู้ (กัน path traversal)
                        val out = File(stage, rel)
                        out.parentFile?.mkdirs()
                        out.outputStream().use { z.copyTo(it, 1 shl 16) }
                    }
                }
            }
            finishStage(stage)
        }
    }

    /** นำเข้าตู้จากโฟลเดอร์ (.bestspace บนแฟลชไดรฟ์/ที่เก็บไฟล์ในเครื่อง) */
    fun importVaultTree(tree: Uri) {
        val app = getApplication<Application>()
        run("กำลังคัดลอกตู้…") {
            var dir = DocumentFile.fromTreeUri(app, tree) ?: throw VaultException("เปิดโฟลเดอร์ไม่ได้")
            if (dir.findFile("vault.json") == null) dir = dir.findFile(".bestspace") ?: throw VaultException("ไม่พบตู้ (vault.json) ในโฟลเดอร์นี้")
            val stage = prepareStage()
            fun copy(d: DocumentFile, out: File) {
                app.contentResolver.openInputStream(d.uri)?.use { i -> out.outputStream().use { i.copyTo(it, 1 shl 16) } }
            }
            for (name in listOf("vault.json", "index.enc")) dir.findFile(name)?.let { copy(it, File(stage, name)) }
            dir.findFile("files")?.listFiles()?.forEach { f ->
                val n = f.name ?: return@forEach
                if (vaultRel("files/$n") != null) copy(f, File(stage, "files/$n"))
            }
            finishStage(stage)
        }
    }

    private fun prepareStage(): File {
        if (vault.exists()) throw VaultException("มีตู้อยู่แล้วในแอปนี้")
        val stage = File(root.parentFile, ".bestspace.import")
        stage.deleteRecursively(); File(stage, "files").mkdirs()
        return stage
    }

    private suspend fun finishStage(stage: File) {
        if (!File(stage, "vault.json").exists() || !File(stage, "index.enc").exists()) {
            stage.deleteRecursively(); throw VaultException("ไม่ใช่ไฟล์สำรองของ BestSpace (ไม่พบ vault.json / index.enc)")
        }
        try { Json.obj(File(stage, "vault.json").readText()) } catch (e: Exception) {
            stage.deleteRecursively(); throw VaultException("vault.json เสียหาย")
        }
        root.deleteRecursively()
        if (!stage.renameTo(root)) throw VaultException("ย้ายตู้ไม่สำเร็จ")
        withContext(Dispatchers.Main) {
            screen = Screen.Unlock
            keyfileMissing = vault.needsKeyfile() && vault.keyfileFor() == null
            notice = "นำเข้าตู้แล้ว" + if (keyfileMissing) " – ตู้นี้ใช้ไฟล์กุญแจ กด \"นำเข้าไฟล์กุญแจ\" ก่อน" else " – ใส่รหัสผ่านเพื่อเปิด"
        }
    }

    private fun vaultRel(path: String): String? {
        val p = path.replace('\\', '/')
        val m = Regex("""(?:^|/)(vault\.json|index\.enc|files/[0-9a-f]{32}\.(?:bsf|bst))$""").find(p) ?: return null
        val rel = m.groupValues[1]
        // ต้องเป็นตู้ชั้นบนสุดใน zip (ไม่ใช่ไฟล์สำรองที่ซ้อนลึก) – ยอมให้มีโฟลเดอร์ครอบได้ 1 ชั้น
        val prefix = p.removeSuffix(rel).trimEnd('/')
        return if (prefix.count { it == '/' } == 0 && !prefix.contains("..")) rel else null
    }

    // ------------------------------------------------------------------ งานเบื้องหลัง
    private fun run(label: String, showProgress: Boolean = false, block: suspend () -> Unit) {
        if (busy != null) return
        busy = label; progress = if (showProgress) 0f else -1f; error = null
        val gen = lockGen
        work = viewModelScope.launch(Dispatchers.Default) {
            try {
                block()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: OutOfMemoryError) {
                withContext(Dispatchers.Main) { error = "หน่วยความจำไม่พอ" }
            } catch (e: Exception) {
                val msg = if (e is VaultException) e.message else "ผิดพลาด: ${e.javaClass.simpleName} ${e.message ?: ""}"
                withContext(Dispatchers.Main) { if (gen == lockGen) error = msg }
            } finally {
                withContext(kotlinx.coroutines.NonCancellable + Dispatchers.Main) {
                    if (gen == lockGen) { busy = null; progress = -1f }
                    if (pendingLockSet) { pendingLockSet = false; lockNow(pendingLock) }
                }
            }
        }
    }

    override fun onCleared() { vault.lock() }
}

/** นับรหัสผิดแบบถาวร (อยู่รอดแม้ปิดแอป) – ผิดครบ 5 ครั้งเริ่มหน่วงเวลา 30 วิ แล้วเพิ่มเท่าตัว สูงสุด 1 ชม. */
class Lockout(private val file: File) {
    private var fails = 0L
    private var until = 0L

    init {
        try { val m = Json.obj(file.readText()); fails = m["fails"].asLong(); until = m["until"].asLong() } catch (_: Exception) {}
    }

    fun waitUntil() = until

    fun fail(): Long {
        fails++
        if (fails >= 5) {
            val sec = minOf(3600L, 30L shl (fails - 5).coerceAtMost(10).toInt())
            until = System.currentTimeMillis() + sec * 1000
        }
        save(); return until
    }

    fun reset() { fails = 0; until = 0; save() }

    fun message(): String =
        if (fails >= 5) "รหัสผ่านไม่ถูกต้อง (ผิด $fails ครั้ง) – ต้องรอก่อนลองใหม่"
        else "รหัสผ่านไม่ถูกต้อง (เหลืออีก ${5 - fails} ครั้งก่อนถูกหน่วงเวลา)"

    private fun save() {
        try {
            file.parentFile?.mkdirs()
            file.writeText(Json.write(linkedMapOf("fails" to fails, "until" to until)))
        } catch (_: Exception) {}
    }
}
