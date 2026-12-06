package com.bestspace.vault.ui

import android.content.Context
import android.database.ContentObserver
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.system.ErrnoException
import android.system.Os
import android.system.OsConstants
import androidx.documentfile.provider.DocumentFile
import com.bestspace.vault.core.CorruptData
import com.bestspace.vault.core.RandomReadSource
import com.bestspace.vault.core.StoreEntry
import com.bestspace.vault.core.VaultException
import com.bestspace.vault.core.VaultStore
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.io.FilterOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** ตำแหน่งตู้: โฟลเดอร์ในเครื่อง/SD card หรือโฟลเดอร์คลาวด์ผ่าน SAF (เช่น PocketCloud) */
sealed class VaultLoc {
    abstract val raw: String
    abstract val displayPath: String
    abstract val shortName: String
    abstract val isRemote: Boolean

    data class Local(val dir: File) : VaultLoc() {
        override val raw: String get() = dir.absolutePath
        override val displayPath: String get() = dir.absolutePath
        override val shortName: String
            get() = if (dir.absolutePath == Storage.defaultVault().absolutePath) "ตู้หลัก"
            else (if (dir.name == ".bestspace") dir.parentFile?.name else dir.name) ?: "ตู้"
        override val isRemote: Boolean get() = false
    }

    data class Saf(val treeUri: Uri, val subPath: String, val label: String) : VaultLoc() {
        override val raw: String get() = encodeSaf(treeUri, subPath, label)
        override val displayPath: String get() = label
        override val shortName: String
            get() {
                val clean = label.removePrefix("☁ ").trim()
                val parts = clean.split('/').map { it.trim() }.filter { it.isNotEmpty() }
                val picked = if (parts.size >= 2 && parts.last() == ".bestspace") parts[parts.size - 2] else parts.lastOrNull()
                return (picked ?: "คลาวด์").take(24)
            }
        override val isRemote: Boolean get() = true
    }

    companion object {
        private const val PREFIX = "saf|"

        fun encodeSaf(uri: Uri, subPath: String, label: String): String =
            "$PREFIX${Uri.encode(uri.toString())}|${Uri.encode(subPath.trim('/'))}|${Uri.encode(label)}"

        fun parse(raw: String?): VaultLoc {
            if (raw.isNullOrBlank()) return Local(Storage.defaultVault())
            if (raw.startsWith(PREFIX)) {
                val parts = raw.removePrefix(PREFIX).split('|')
                val uriStr = parts.getOrNull(0)?.let { Uri.decode(it) }
                val sub = parts.getOrNull(1)?.let { Uri.decode(it) } ?: ""
                val lbl = parts.getOrNull(2)?.let { Uri.decode(it) } ?: "☁ คลาวด์"
                if (!uriStr.isNullOrBlank()) return Saf(Uri.parse(uriStr), sub, lbl)
            }
            return Local(File(raw))
        }

        fun friendlySafLabel(ctx: Context, treeUri: Uri, subPath: String): String {
            val docName = try { DocumentFile.fromTreeUri(ctx, treeUri)?.name } catch (_: Exception) { null }
            val auth = treeUri.authority ?: ""
            val isPocketCloud = auth.contains("pocketcloud", ignoreCase = true)
            val base = when {
                isPocketCloud -> {
                    val treeId = try { DocumentsContract.getTreeDocumentId(treeUri) } catch (_: Exception) { "" }
                    val rel = treeId.substringAfter(':', "").trim('/')
                    when {
                        rel.isNotEmpty() -> "☁ PocketCloud / $rel"
                        !docName.isNullOrBlank() -> "☁ PocketCloud / $docName"
                        else -> "☁ PocketCloud"
                    }
                }
                !docName.isNullOrBlank() -> "☁ $docName"
                else -> "☁ คลาวด์"
            }
            val cleanSub = subPath.trim('/')
            return if (cleanSub.isEmpty()) base else "$base / $cleanSub"
        }
    }
}

/**
 * อ่านไฟล์แบบสุ่มตำแหน่งผ่าน ParcelFileDescriptor ด้วย Os.pread
 * เมื่อใช้กับ PocketCloudDocumentsProvider จะยิงตรงไปที่ CloudRangeProxyCallback (HTTP 206 Range)
 * โดยไม่ต้องดาวน์โหลดไฟล์ทั้งก้อนลงเครื่อง
 * - จำกัดการอ่านต่อครั้งไม่เกิน 128 KB (ขนาดมาตรฐานของ Android FUSE ProxyFileDescriptor)
 * - หากการเชื่อมต่อคลาวด์สะดุดหรือได้ EOF ก่อนจบ จะปิดแล้วเปิด PFD ใหม่และลองซ้ำให้อัตโนมัติ
 */
class SafRandomReadSource(
    initialPfd: ParcelFileDescriptor,
    private val fallbackLength: Long,
    private val reopen: (() -> ParcelFileDescriptor)? = null,
) : RandomReadSource {
    companion object {
        private const val MAX_PREAD_BYTES = 128 * 1024
    }

    private val pfdRef = java.util.concurrent.atomic.AtomicReference<ParcelFileDescriptor?>(initialPfd)
    @Volatile private var closed = false
    // แคชข้อมูลเข้ารหัส (.bsf) ล่วงหน้า 128 KB ตามขนาดบล็อก FUSE → ลดจำนวนรอบ Os.pread ลงราวครึ่งหนึ่งขณะสตรีมวิดีโอ
    private val rawBuf = ByteArray(MAX_PREAD_BYTES)
    private var rawOff = -1L
    private var rawLen = 0

    override val length: Long
        get() = pfdRef.get()?.statSize?.takeIf { it >= 0L } ?: fallbackLength

    @Synchronized
    override fun readFullyAt(offset: Long, buf: ByteArray, off: Int, len: Int) {
        if (closed) throw IOException("ปิดตัวอ่านแล้ว")
        var got = 0
        var retries = 0
        while (got < len) {
            if (closed) throw IOException("ปิดตัวอ่านแล้ว")
            val curOff = offset + got
            val need = len - got
            // ใช้ข้อมูลเข้ารหัสที่โหลดเผื่อไว้ในหน้าต่าง 128 KB ก่อน
            if (rawOff >= 0L && curOff >= rawOff && curOff < rawOff + rawLen) {
                val start = (curOff - rawOff).toInt()
                val avail = rawLen - start
                val copy = minOf(need, avail)
                System.arraycopy(rawBuf, start, buf, off + got, copy)
                got += copy
                retries = 0
                continue
            }
            val cur = pfdRef.get() ?: throw IOException("ปิดตัวอ่านแล้ว")
            val totalLen = length
            val useWindow = need < MAX_PREAD_BYTES
            val ask = if (useWindow) {
                if (totalLen > curOff) minOf(MAX_PREAD_BYTES.toLong(), totalLen - curOff).toInt().coerceAtLeast(need)
                else need
            } else {
                MAX_PREAD_BYTES
            }
            val n = try {
                if (useWindow) Os.pread(cur.fileDescriptor, rawBuf, 0, ask, curOff)
                else Os.pread(cur.fileDescriptor, buf, off + got, ask, curOff)
            } catch (e: ErrnoException) {
                if (closed) throw IOException("ปิดตัวอ่านแล้ว")
                if (e.errno == OsConstants.EINTR) continue
                if (reopen != null && retries < 2) {
                    retries++
                    reopenPfd(retries)
                    continue
                }
                val errName = try { OsConstants.errnoName(e.errno) } catch (_: Exception) { e.errno.toString() }
                throw IOException("อ่านจากคลาวด์ไม่สำเร็จ ($errName @$curOff/${length})", e)
            }
            if (closed) throw IOException("ปิดตัวอ่านแล้ว")
            if (n <= 0) {
                if (reopen != null && retries < 2) {
                    retries++
                    reopenPfd(retries)
                    continue
                }
                throw IOException("คลาวด์ส่งข้อมูลไม่ครบ (@$curOff/${length}, stat=${cur.statSize})")
            }
            if (useWindow) {
                rawOff = curOff
                rawLen = n
                val copy = minOf(need, n)
                System.arraycopy(rawBuf, 0, buf, off + got, copy)
                got += copy
            } else {
                got += n
            }
            retries = 0
        }
    }

    private fun reopenPfd(attempt: Int) {
        if (closed) throw IOException("ปิดตัวอ่านแล้ว")
        rawOff = -1L
        rawLen = 0
        try { pfdRef.getAndSet(null)?.close() } catch (_: Exception) {}
        try { Thread.sleep(150L * attempt) } catch (_: InterruptedException) { throw IOException("ถูกยกเลิก") }
        if (closed) throw IOException("ปิดตัวอ่านแล้ว")
        val fn = reopen ?: throw IOException("เปิดการเชื่อมต่อคลาวด์ใหม่ไม่ได้")
        val fresh = fn()
        if (closed) {
            try { fresh.close() } catch (_: Exception) {}
            throw IOException("ปิดตัวอ่านแล้ว")
        }
        pfdRef.set(fresh)
    }

    /** ปิดแบบไม่รอ lock เพื่อปลดบล็อก Os.pread ทันทีเมื่อผู้ใช้กดย้อนกลับ (กันค้าง/ANR) */
    override fun close() {
        closed = true
        val old = pfdRef.getAndSet(null)
        try { old?.close() } catch (_: Exception) {}
    }
}

/**
 * VaultStore บน Android SAF (ออกแบบให้ทำงานร่วมกับ PocketCloudDocumentsProvider ของ titipongbest/privatecloud)
 * - อ่าน/สตรีม/กรอวิดีโอผ่าน ParcelFileDescriptor + Os.pread (HTTP 206 Range) ไม่เปลืองพื้นที่เครื่อง
 * - เขียน/เพิ่ม/ลบไฟล์ผ่าน SAF พร้อมรอการอัปโหลดจาก PocketCloudDocumentsProvider ให้เสร็จจริงก่อนคืนค่า
 */
class SafVaultStore(
    private val ctx: Context,
    val treeUri: Uri,
    rawSubPath: String = "",
    override val displayPath: String = VaultLoc.friendlySafLabel(ctx, treeUri, rawSubPath),
) : VaultStore {
    val subPath: String = rawSubPath.trim('/')
    private val cr = ctx.contentResolver
    private val authority: String = treeUri.authority ?: ""
    private val treeDocId: String = try { DocumentsContract.getTreeDocumentId(treeUri) } catch (_: Exception) { "" }
    private val isPocketCloud: Boolean = authority.contains("pocketcloud", ignoreCase = true) && treeDocId.contains(':')
    private val pcRootId: String = if (isPocketCloud) treeDocId.substringBefore(':') else ""
    private val pcBaseRel: String = if (isPocketCloud) treeDocId.substringAfter(':').trim('/') else ""
    private val docCache = ConcurrentHashMap<String, Uri>()
    private val missingThumbs = ConcurrentHashMap.newKeySet<String>()
    private val warmLock = Any()
    @Volatile private var filesWarmedAtMs: Long = 0L
    @Volatile private var knownThumbs: MutableSet<String> = ConcurrentHashMap.newKeySet()
    private val knownSizes = ConcurrentHashMap<String, Long>()

    override val id: String = VaultLoc.encodeSaf(treeUri, subPath, displayPath)
    override val isRemote: Boolean = true
    override val localRoot: File? = null

    private fun isFilesWarmed(): Boolean =
        filesWarmedAtMs > 0L && (System.currentTimeMillis() - filesWarmedAtMs) < 90_000L

    /**
     * สแกนโฟลเดอร์ files/ บน PocketCloud เพียง 1 ครั้ง (เฉพาะเมื่อจำนวนไฟล์ <= 3500 เพื่อไม่ให้เกินแคช 8,000 ของ PocketCloud)
     * ประโยชน์ 2 ต่อ:
     * 1) เติม metaCache ของ PocketCloudDocumentsProvider → openFileDescriptor ไม่ต้องยิง HEAD ทุกไฟล์ (เร็วขึ้น ~2 เท่า)
     * 2) รู้ทันทีว่าไฟล์ไหนไม่มี .bst → ข้ามไปถอดรูป/วิดีโอเลยไม่ต้องเสียรอบเครือข่าย
     */
    fun warmFilesCache(expectedVaultFiles: Int) {
        if (!isPocketCloud || expectedVaultFiles > 3500) return
        if (isFilesWarmed()) return
        synchronized(warmLock) {
            if (isFilesWarmed()) return
            val entries = try { list("files") } catch (_: Exception) { return }
            if (entries.isEmpty()) return
            val thumbs = ConcurrentHashMap.newKeySet<String>()
            val sizes = HashMap<String, Long>(entries.size * 2)
            for (e in entries) {
                if (e.isDir) continue
                val rel = "files/${e.name}"
                if (e.size > 0L) sizes[rel] = e.size
                if (e.name.endsWith(".bst") && e.size >= 32L) thumbs.add(rel)
            }
            knownThumbs = thumbs
            knownSizes.clear()
            knownSizes.putAll(sizes)
            missingThumbs.clear()
            filesWarmedAtMs = System.currentTimeMillis()
        }
    }

    private data class DocMeta(val uri: Uri, val size: Long, val lastModified: Long, val isDir: Boolean, val flags: Int)

    private fun norm(relPath: String): String = relPath.trim('/').replace('\\', '/')

    private fun pcDocId(relPath: String): String {
        val clean = norm(relPath)
        val joined = listOf(pcBaseRel, subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
        return "$pcRootId:$joined"
    }

    private fun pcDocUri(relPath: String): Uri =
        DocumentsContract.buildDocumentUriUsingTree(treeUri, pcDocId(relPath))

    private fun queryMeta(uri: Uri): DocMeta? {
        val proj = arrayOf(
            Document.COLUMN_MIME_TYPE,
            Document.COLUMN_SIZE,
            Document.COLUMN_LAST_MODIFIED,
            Document.COLUMN_FLAGS,
        )
        return try {
            cr.query(uri, proj, null, null, null)?.use { c ->
                if (!c.moveToFirst()) return null
                val mime = if (c.isNull(0)) "" else c.getString(0) ?: ""
                val size = if (c.isNull(1)) 0L else c.getLong(1)
                val mod = if (c.isNull(2)) 0L else c.getLong(2)
                val flags = if (c.isNull(3)) 0 else c.getInt(3)
                DocMeta(uri, size, mod, mime == Document.MIME_TYPE_DIR, flags)
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun resolveUri(relPath: String): Uri? {
        val clean = norm(relPath)
        if (isPocketCloud) return pcDocUri(clean)
        val treeRootUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, treeDocId)
        val fullParts = listOf(subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
        if (fullParts.isEmpty()) return treeRootUri
        docCache[fullParts]?.let { cached ->
            if (queryMeta(cached) != null) return cached
            docCache.remove(fullParts)
        }
        var curUri = treeRootUri
        var acc = ""
        for (seg in fullParts.split('/').filter { it.isNotEmpty() }) {
            acc = if (acc.isEmpty()) seg else "$acc/$seg"
            val cached = docCache[acc]
            if (cached != null) {
                curUri = cached
                continue
            }
            val curDocId = DocumentsContract.getDocumentId(curUri)
            val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, curDocId)
            var found: Uri? = null
            try {
                cr.query(childrenUri, arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME), null, null, null)?.use { c ->
                    while (c.moveToNext()) {
                        val cid = c.getString(0) ?: continue
                        val name = c.getString(1) ?: continue
                        val childUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, cid)
                        val key = if (acc == seg) name else "${acc.substringBeforeLast('/')}/$name"
                        docCache[key] = childUri
                        if (name == seg) found = childUri
                    }
                }
            } catch (_: Exception) {
                return null
            }
            curUri = found ?: return null
        }
        return curUri
    }

    private fun ensureDir(relDir: String): Uri {
        val clean = norm(relDir)
        val fullParts = listOf(subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
        if (isPocketCloud) {
            val targetUri = pcDocUri(clean)
            if (queryMeta(targetUri)?.isDir == true) return targetUri
            var curId = treeDocId
            var curRel = ""
            for (seg in fullParts.split('/').filter { it.isNotEmpty() }) {
                val nextRel = if (curRel.isEmpty()) seg else "$curRel/$seg"
                val nextId = if (pcBaseRel.isEmpty()) "$pcRootId:$nextRel" else "$pcRootId:$pcBaseRel/$nextRel"
                val nextUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, nextId)
                if (queryMeta(nextUri)?.isDir != true) {
                    val parentUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, curId)
                    try {
                        DocumentsContract.createDocument(cr, parentUri, Document.MIME_TYPE_DIR, seg)
                    } catch (e: Exception) {
                        throw VaultException("สร้างโฟลเดอร์ $seg บนคลาวด์ไม่ได้ (${e.message ?: "ตรวจโหมดอ่านอย่างเดียวของเซิร์ฟเวอร์"})")
                    } ?: throw VaultException("สร้างโฟลเดอร์ $seg บนคลาวด์ไม่ได้ (ตรวจโหมดอ่านอย่างเดียวของเซิร์ฟเวอร์)")
                }
                curId = nextId
                curRel = nextRel
            }
            return targetUri
        }

        val treeRootUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, treeDocId)
        if (fullParts.isEmpty()) return treeRootUri
        var curUri = treeRootUri
        var acc = ""
        for (seg in fullParts.split('/').filter { it.isNotEmpty() }) {
            acc = if (acc.isEmpty()) seg else "$acc/$seg"
            val existing = resolveGenericChild(curUri, acc, seg)
            curUri = if (existing != null) {
                existing
            } else {
                val created = try {
                    DocumentsContract.createDocument(cr, curUri, Document.MIME_TYPE_DIR, seg)
                } catch (e: Exception) {
                    throw VaultException("สร้างโฟลเดอร์ $seg บนคลาวด์ไม่ได้ (${e.message ?: "ตรวจสิทธิ์เขียน"})")
                } ?: throw VaultException("สร้างโฟลเดอร์ $seg บนคลาวด์ไม่ได้")
                docCache[acc] = created
                created
            }
        }
        return curUri
    }

    private fun resolveGenericChild(parentUri: Uri, fullKey: String, name: String): Uri? {
        docCache[fullKey]?.let { if (queryMeta(it) != null) return it else docCache.remove(fullKey) }
        val parentId = DocumentsContract.getDocumentId(parentUri)
        val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, parentId)
        var found: Uri? = null
        try {
            cr.query(childrenUri, arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME), null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val cid = c.getString(0) ?: continue
                    val n = c.getString(1) ?: continue
                    val childUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, cid)
                    val siblingKey = if (fullKey.contains('/')) "${fullKey.substringBeforeLast('/')}/$n" else n
                    docCache[siblingKey] = childUri
                    if (n == name) found = childUri
                }
            }
        } catch (_: Exception) {}
        return found
    }

    override fun exists(relPath: String): Boolean {
        val uri = resolveUri(relPath) ?: return false
        return queryMeta(uri) != null
    }

    override fun isDir(relPath: String): Boolean {
        val uri = resolveUri(relPath) ?: return false
        return queryMeta(uri)?.isDir == true
    }

    override fun sizeOf(relPath: String): Long {
        val uri = resolveUri(relPath) ?: return 0L
        return queryMeta(uri)?.size ?: 0L
    }

    override fun readBytes(relPath: String): ByteArray {
        val clean = norm(relPath)
        val isThumb = clean.endsWith(".bst")
        if (isThumb) {
            if (clean in missingThumbs) throw FileNotFoundException("ไม่พบภาพย่อ $clean")
            if (isFilesWarmed() && clean !in knownThumbs) throw FileNotFoundException("ไม่พบภาพย่อ $clean")
        }
        val isRootMeta = isPocketCloud && !clean.contains('/')
        var lastBytes: ByteArray? = null
        val attempts = if (isRootMeta) 2 else 1
        for (attempt in 0 until attempts) {
            // สำหรับไฟล์ metadata ระดับรูท (vault.json, index.enc ฯลฯ) บน PocketCloud:
            // สั่ง list("") เพื่อบังคับ PocketCloudDocumentsProvider รีเฟรช metaCache จากเซิร์ฟเวอร์
            // ป้องกันแคชขนาดเก่า 2 นาทีที่ทำให้ CloudRangeProxyCallback ตัดท้ายไฟล์ index.enc
            var expectedSize = -1L
            if (isRootMeta) {
                val fresh = list("").firstOrNull { !it.isDir && it.name == clean }
                if (fresh != null) expectedSize = fresh.size
            } else if (isPocketCloud && isFilesWarmed()) {
                knownSizes[clean]?.takeIf { it > 0L }?.let { expectedSize = it }
            }
            val uri = resolveUri(clean) ?: throw FileNotFoundException("ไม่พบไฟล์ $relPath บนคลาวด์")
            var got: ByteArray? = null
            if (isPocketCloud) {
                val pfd = try {
                    cr.openFileDescriptor(uri, "r")
                        ?: throw FileNotFoundException("เปิดอ่าน $relPath บนคลาวด์ไม่ได้")
                } catch (e: FileNotFoundException) {
                    if (isThumb) {
                        if (missingThumbs.size >= 4000) missingThumbs.clear()
                        missingThumbs.add(clean)
                    }
                    throw e
                }
                pfd.use { fd ->
                    val pfdSize = fd.statSize
                    val targetSize = when {
                        expectedSize > 0L -> expectedSize
                        pfdSize > 0L -> pfdSize
                        else -> -1L
                    }
                    if (targetSize == 0L || (expectedSize <= 0L && pfdSize == 0L)) {
                        if (isThumb) {
                            if (missingThumbs.size >= 4000) missingThumbs.clear()
                            missingThumbs.add(clean)
                        }
                        got = ByteArray(0)
                    } else if (targetSize in 1L..(64L * 1024 * 1024)) {
                        val out = ByteArray(targetSize.toInt())
                        var off = 0
                        while (off < out.size) {
                            val n = try {
                                Os.pread(fd.fileDescriptor, out, off, out.size - off, off.toLong())
                            } catch (e: ErrnoException) {
                                if (e.errno == OsConstants.EINTR) continue
                                throw IOException("อ่านไฟล์ $relPath จากคลาวด์ไม่สำเร็จ (${e.message})", e)
                            }
                            if (n <= 0) break
                            off += n
                        }
                        if (off == out.size) got = out
                    }
                }
            }
            val bytes = got ?: openInput(clean).use { it.readBytes() }
            lastBytes = bytes
            if (expectedSize <= 0L || bytes.size.toLong() == expectedSize) return bytes
            try { Thread.sleep(150) } catch (_: InterruptedException) { break }
        }
        return lastBytes ?: ByteArray(0)
    }

    override fun openInput(relPath: String): InputStream {
        val uri = resolveUri(relPath) ?: throw FileNotFoundException("ไม่พบไฟล์ $relPath บนคลาวด์")
        return cr.openInputStream(uri) ?: throw FileNotFoundException("เปิดอ่าน $relPath บนคลาวด์ไม่ได้")
    }

    override fun openRandomRead(relPath: String): RandomReadSource {
        val clean = norm(relPath)
        fun openPfd(): ParcelFileDescriptor {
            val uri = resolveUri(clean) ?: throw FileNotFoundException("ไม่พบไฟล์ $relPath บนคลาวด์")
            var pfd = cr.openFileDescriptor(uri, "r") ?: throw FileNotFoundException("เปิดอ่าน $relPath บนคลาวด์ไม่ได้")
            if (isPocketCloud && pfd.statSize == 0L) {
                try { pfd.close() } catch (_: Exception) {}
                try { Thread.sleep(150) } catch (_: InterruptedException) {}
                pfd = cr.openFileDescriptor(uri, "r") ?: throw FileNotFoundException("เปิดอ่าน $relPath บนคลาวด์ไม่ได้")
            }
            return pfd
        }
        val pfd = openPfd()
        val uri = resolveUri(clean)
        val fallback = if (pfd.statSize >= 0L) pfd.statSize else (uri?.let { queryMeta(it)?.size } ?: 0L)
        return SafRandomReadSource(pfd, fallback, reopen = ::openPfd)
    }

    override fun ensureDirs() {
        ensureDir("")
        ensureDir("files")
    }

    override fun writeAtomic(relPath: String, data: ByteArray, secureReplace: Boolean) {
        writeStream(relPath) { out ->
            out.write(data)
            data.size.toLong()
        }
    }

    private class CountingOut(out: OutputStream) : FilterOutputStream(out) {
        var count: Long = 0L
            private set

        override fun write(b: Int) {
            out.write(b)
            count++
        }

        override fun write(b: ByteArray, off: Int, len: Int) {
            out.write(b, off, len)
            count += len
        }
    }

    override fun <T> writeStream(relPath: String, writer: (OutputStream) -> T): T {
        val clean = norm(relPath)
        missingThumbs.remove(clean)
        val parentRel = if (clean.contains('/')) clean.substringBeforeLast('/') else ""
        val fileName = clean.substringAfterLast('/')
        val parentUri = ensureDir(parentRel)

        var createdNew = false
        val existingMeta = resolveUri(clean)?.let { queryMeta(it) }
        if (isPocketCloud && existingMeta != null && (existingMeta.flags and Document.FLAG_SUPPORTS_WRITE) == 0) {
            throw VaultException("เซิร์ฟเวอร์ PocketCloud เปิดโหมดอ่านอย่างเดียว – เปิดสิทธิ์เขียนในแอป Server ก่อน")
        }
        val docUri = if (existingMeta != null) {
            existingMeta.uri
        } else {
            val created = try {
                DocumentsContract.createDocument(cr, parentUri, "application/octet-stream", fileName)
            } catch (e: Exception) {
                throw VaultException("สร้างไฟล์ $fileName บนคลาวด์ไม่ได้ (${e.message ?: "ตรวจโหมดอ่านอย่างเดียวของเซิร์ฟเวอร์"})")
            } ?: throw VaultException("สร้างไฟล์ $fileName บนคลาวด์ไม่ได้ (ตรวจโหมดอ่านอย่างเดียวของเซิร์ฟเวอร์)")
            createdNew = true
            if (!isPocketCloud) {
                val fullKey = listOf(subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
                docCache[fullKey] = created
            }
            created
        }

        val pfd = try {
            cr.openFileDescriptor(docUri, "wt")
                ?: throw VaultException("เปิดเขียนไฟล์ $fileName บนคลาวด์ไม่ได้")
        } catch (e: Exception) {
            if (createdNew) try { DocumentsContract.deleteDocument(cr, docUri) } catch (_: Exception) {}
            throw if (e is VaultException) e else VaultException("เปิดเขียนไฟล์ $fileName บนคลาวด์ไม่ได้ (${e.message})")
        }

        val counting = CountingOut(BufferedOutputStream(FileOutputStream(pfd.fileDescriptor), 1 shl 16))
        val result: T
        try {
            result = writer(counting)
            counting.flush()
        } catch (e: Throwable) {
            try { pfd.closeWithError(e.message ?: "aborted") } catch (_: Exception) { try { pfd.close() } catch (_: Exception) {} }
            if (createdNew) try { DocumentsContract.deleteDocument(cr, docUri) } catch (_: Exception) {}
            throw e
        }

        // PocketCloudDocumentsProvider อัปโหลดไฟล์แบบ async ใน onCloseListener หลัง pfd.close()
        // แล้วแจ้ง notifyChildrenChanged(parent) เมื่ออัปโหลดเสร็จจริง → ดัก observer ไว้ก่อนปิด pfd
        if (!isPocketCloud) {
            pfd.close()
            return result
        }

        val parentDocId = pcDocId(parentRel)
        val notifyUri = DocumentsContract.buildChildDocumentsUri(authority, parentDocId)
        val notified = AtomicBoolean(false)
        val latch = CountDownLatch(1)
        val observer = object : ContentObserver(null) {
            override fun onChange(selfChange: Boolean) {
                notified.set(true)
                latch.countDown()
            }
            override fun onChange(selfChange: Boolean, uri: Uri?) {
                notified.set(true)
                latch.countDown()
            }
        }
        cr.registerContentObserver(notifyUri, false, observer)
        try {
            pfd.close()
            val expectedBytes = counting.count
            val timeoutMs = (25_000L + expectedBytes / 40_000L).coerceAtMost(600_000L)
            val deadline = System.currentTimeMillis() + timeoutMs
            var confirmed = false
            while (System.currentTimeMillis() < deadline) {
                val left = (deadline - System.currentTimeMillis()).coerceIn(1L, 500L)
                if (!notified.get()) latch.await(left, TimeUnit.MILLISECONDS)
                val m = queryMeta(docUri)
                if (notified.get()) {
                    if (m != null && (expectedBytes == 0L || m.size == expectedBytes)) {
                        confirmed = true
                        break
                    }
                    // แจ้งเตือนค้างจาก createDocument ก่อนหน้า → รออีกนิดแล้วเช็กขนาดใหม่
                    try { Thread.sleep(250) } catch (_: InterruptedException) { break }
                } else if (m != null && (
                        (createdNew && expectedBytes > 0L && m.size == expectedBytes) ||
                        (!createdNew && existingMeta != null && m.size == expectedBytes &&
                            (m.size != existingMeta.size || m.lastModified != existingMeta.lastModified))
                    )
                ) {
                    confirmed = true
                    break
                }
            }
            if (!confirmed) {
                val m = queryMeta(docUri)
                val ok = m != null && (
                    if (createdNew) (expectedBytes == 0L || m.size == expectedBytes)
                    else (m.size == expectedBytes && (existingMeta == null || m.size != existingMeta.size || m.lastModified != existingMeta.lastModified))
                )
                if (!ok) {
                    if (createdNew) try { DocumentsContract.deleteDocument(cr, docUri) } catch (_: Exception) {}
                    throw VaultException("อัปโหลดไฟล์ $fileName ไปยังคลาวด์ไม่สำเร็จ (ตรวจสอบการเชื่อมต่อ PocketCloud)")
                }
            }
            if (clean.endsWith(".bst") && counting.count >= 32L) knownThumbs.add(clean)
            if (counting.count > 0L) knownSizes[clean] = counting.count
            return result
        } finally {
            try { cr.unregisterContentObserver(observer) } catch (_: Exception) {}
        }
    }

    override fun delete(relPath: String, secure: Boolean): Boolean {
        val clean = norm(relPath)
        knownThumbs.remove(clean)
        knownSizes.remove(clean)
        if (clean.endsWith(".bst")) {
            if (missingThumbs.size >= 4000) missingThumbs.clear()
            missingThumbs.add(clean)
        }
        val uri = resolveUri(clean) ?: return true
        val ok = try { DocumentsContract.deleteDocument(cr, uri) } catch (_: Exception) { false }
        if (!isPocketCloud) {
            val fullKey = listOf(subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
            docCache.remove(fullKey)
        }
        return ok
    }

    override fun rename(relPath: String, newName: String): Boolean {
        val clean = norm(relPath)
        val uri = resolveUri(clean) ?: return false
        val renamed = try { DocumentsContract.renameDocument(cr, uri, newName) } catch (_: Exception) { null }
        if (!isPocketCloud) docCache.clear()
        return renamed != null
    }

    override fun list(relDir: String): List<StoreEntry> {
        val clean = norm(relDir)
        val dirUri = resolveUri(clean) ?: return emptyList()
        val dirDocId = try { DocumentsContract.getDocumentId(dirUri) } catch (_: Exception) { return emptyList() }
        val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, dirDocId)
        val proj = arrayOf(
            Document.COLUMN_DOCUMENT_ID,
            Document.COLUMN_DISPLAY_NAME,
            Document.COLUMN_MIME_TYPE,
            Document.COLUMN_SIZE,
            Document.COLUMN_LAST_MODIFIED,
        )
        val out = ArrayList<StoreEntry>()
        val prefix = listOf(subPath, clean).filter { it.isNotEmpty() }.joinToString("/")
        try {
            cr.query(childrenUri, proj, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val cid = c.getString(0) ?: continue
                    val name = c.getString(1) ?: continue
                    val mime = if (c.isNull(2)) "" else c.getString(2) ?: ""
                    val size = if (c.isNull(3)) 0L else c.getLong(3)
                    val mod = if (c.isNull(4)) 0L else c.getLong(4)
                    val isDir = mime == Document.MIME_TYPE_DIR
                    out.add(StoreEntry(name, if (isDir) 0L else size, mod, isDir))
                    if (!isPocketCloud) {
                        val childUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, cid)
                        val key = if (prefix.isEmpty()) name else "$prefix/$name"
                        docCache[key] = childUri
                    }
                }
            }
        } catch (_: Exception) {}
        return out
    }

    /** ตรวจว่า targetUri อยู่ภายในหรือเป็นโฟลเดอร์เดียวกับตู้นี้บน SAF หรือไม่ */
    fun containsSafUri(targetUri: Uri): Boolean {
        if (targetUri.authority != authority) return false
        val targetId = try {
            if (DocumentsContract.isTreeUri(targetUri)) DocumentsContract.getTreeDocumentId(targetUri)
            else DocumentsContract.getDocumentId(targetUri)
        } catch (_: Exception) {
            return false
        }
        val myId = if (isPocketCloud) pcDocId("") else try {
            resolveUri("")?.let { DocumentsContract.getDocumentId(it) } ?: treeDocId
        } catch (_: Exception) { treeDocId }
        if (targetId == myId) return true
        if (isPocketCloud && targetId.startsWith("$pcRootId:")) {
            val myPath = myId.substringAfter(':').trim('/')
            val tgtPath = targetId.substringAfter(':').trim('/')
            if (myPath.isEmpty()) return true
            return tgtPath == myPath || tgtPath.startsWith("$myPath/")
        }
        return false
    }
}
