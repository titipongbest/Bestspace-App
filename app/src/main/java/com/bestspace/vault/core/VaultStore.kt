package com.bestspace.vault.core

import java.io.BufferedOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.io.RandomAccessFile

/** แหล่งอ่านไฟล์แบบสุ่มตำแหน่ง (ใช้ได้ทั้งไฟล์บนดิสก์และ Android SAF ProxyFileDescriptor) */
interface RandomReadSource : AutoCloseable {
    val length: Long
    /** อ่านข้อมูลให้ครบ len ไบต์ที่ตำแหน่ง offset (อ่านไม่ครบ = CorruptData) */
    fun readFullyAt(offset: Long, buf: ByteArray, off: Int = 0, len: Int = buf.size)
}

/** อ่านแบบสุ่มตำแหน่งจากไฟล์ในเครื่องด้วย RandomAccessFile */
class FileRandomReadSource(file: File) : RandomReadSource {
    private val raf = RandomAccessFile(file, "r")
    override val length: Long get() = raf.length()

    @Synchronized
    override fun readFullyAt(offset: Long, buf: ByteArray, off: Int, len: Int) {
        raf.seek(offset)
        raf.readFully(buf, off, len)
    }

    @Synchronized
    override fun close() {
        raf.close()
    }
}

/** ข้อมูลรายการไฟล์/โฟลเดอร์ภายใน VaultStore */
data class StoreEntry(val name: String, val size: Long, val lastModified: Long, val isDir: Boolean)

/**
 * ชั้นจัดเก็บไฟล์ของตู้ BestSpace
 * - FileVaultStore: โฟลเดอร์จริงบนเครื่อง / SD card (พฤติกรรมเดิมทุกประการ)
 * - SafVaultStore: โฟลเดอร์บนคลาวด์ผ่าน Android SAF (เช่น PocketCloudDocumentsProvider)
 */
interface VaultStore {
    /** รหัสระบุตู้ (เช่น absolutePath หรือ saf|...) */
    val id: String
    /** ข้อความตำแหน่งตู้ที่แสดงให้ผู้ใช้เห็น */
    val displayPath: String
    /** true = อยู่บน SAF/คลาวด์ (ไม่มี path จริงบนดิสก์) */
    val isRemote: Boolean get() = false
    /** โฟลเดอร์จริงในเครื่อง (null เมื่อเป็น SAF/คลาวด์) */
    val localRoot: File? get() = null

    fun exists(relPath: String): Boolean
    fun isDir(relPath: String): Boolean
    fun sizeOf(relPath: String): Long
    fun readBytes(relPath: String): ByteArray
    fun openInput(relPath: String): InputStream
    fun openRandomRead(relPath: String): RandomReadSource

    /** สร้างโฟลเดอร์รากและโฟลเดอร์ files/ ให้พร้อมใช้งาน */
    fun ensureDirs()
    /** เขียนไฟล์ทั้งก้อนอย่างปลอดภัย */
    fun writeAtomic(relPath: String, data: ByteArray, secureReplace: Boolean = false)
    /** เขียนไฟล์ขนาดใหญ่แบบสตรีม (เช่น .bsf) */
    fun <T> writeStream(relPath: String, writer: (OutputStream) -> T): T
    /** ลบไฟล์ (secure = true จะเขียนทับแบบสุ่มบนดิสก์จริง) */
    fun delete(relPath: String, secure: Boolean = true): Boolean
    /** เปลี่ยนชื่อไฟล์ในโฟลเดอร์เดียวกัน (แทนที่ปลายทางถ้ามี) */
    fun rename(relPath: String, newName: String): Boolean
    /** รายการไฟล์ในโฟลเดอร์ (relDir = "" คือรากของตู้, "files" คือโฟลเดอร์ files/) */
    fun list(relDir: String): List<StoreEntry>
    /** สร้าง .nomedia (เฉพาะดิสก์จริง) */
    fun touchNoMedia() {}
}

/** จัดเก็บตู้บนไฟล์ระบบจริง (เครื่อง / SD card) */
class FileVaultStore(val root: File) : VaultStore {
    override val id: String get() = try { root.canonicalPath } catch (_: Exception) { root.absolutePath }
    override val displayPath: String get() = root.absolutePath
    override val isRemote: Boolean get() = false
    override val localRoot: File get() = root

    private fun file(relPath: String): File = if (relPath.isEmpty()) root else File(root, relPath)

    override fun exists(relPath: String): Boolean = file(relPath).exists()
    override fun isDir(relPath: String): Boolean = file(relPath).isDirectory
    override fun sizeOf(relPath: String): Long = file(relPath).length()
    override fun readBytes(relPath: String): ByteArray = file(relPath).readBytes()
    override fun openInput(relPath: String): InputStream = FileInputStream(file(relPath))
    override fun openRandomRead(relPath: String): RandomReadSource = FileRandomReadSource(file(relPath))

    override fun ensureDirs() {
        val fd = File(root, "files")
        root.mkdirs()
        fd.mkdirs()
        if (!fd.isDirectory) throw VaultException("สร้างโฟลเดอร์ตู้ไม่ได้: ${root.path}")
    }

    override fun writeAtomic(relPath: String, data: ByteArray, secureReplace: Boolean) {
        val f = file(relPath)
        f.parentFile?.mkdirs()
        if (secureReplace) Vault.replaceSecure(f, data) else Vault.atomicWrite(f, data)
    }

    override fun <T> writeStream(relPath: String, writer: (OutputStream) -> T): T {
        val target = file(relPath)
        val parent = target.parentFile ?: root
        parent.mkdirs()
        val tmp = File(parent, target.name + ".tmp")
        try {
            val res = FileOutputStream(tmp).use { out ->
                val bo = BufferedOutputStream(out, 1 shl 16)
                val r = writer(bo)
                bo.flush()
                out.fd.sync()
                r
            }
            if (!tmp.renameTo(target)) {
                target.delete()
                if (!tmp.renameTo(target)) throw VaultException("บันทึกไฟล์ไม่สำเร็จ")
            }
            Vault.fsyncDir(parent)
            return res
        } catch (e: Exception) {
            tmp.delete()
            throw e
        }
    }

    override fun delete(relPath: String, secure: Boolean): Boolean {
        val f = file(relPath)
        return if (secure) Vault.secureDelete(f) else f.delete()
    }

    override fun rename(relPath: String, newName: String): Boolean {
        val src = file(relPath)
        val dst = File(src.parentFile ?: root, newName)
        if (src.renameTo(dst)) {
            Vault.fsyncDir(dst.parentFile)
            return true
        }
        dst.delete()
        val ok = src.renameTo(dst)
        if (ok) Vault.fsyncDir(dst.parentFile)
        return ok
    }

    override fun list(relDir: String): List<StoreEntry> {
        val d = file(relDir)
        return d.listFiles()?.map { f ->
            StoreEntry(f.name, if (f.isFile) f.length() else 0L, f.lastModified(), f.isDirectory)
        } ?: emptyList()
    }

    override fun touchNoMedia() {
        try { File(root, ".nomedia").createNewFile() } catch (_: Exception) {}
    }
}
