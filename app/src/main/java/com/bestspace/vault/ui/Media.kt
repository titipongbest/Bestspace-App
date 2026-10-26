package com.bestspace.vault.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.media.MediaDataSource
import android.media.MediaMetadataRetriever
import androidx.exifinterface.media.ExifInterface
import com.bestspace.vault.core.DecryptedReader
import com.bestspace.vault.core.Vault
import java.io.ByteArrayOutputStream

/** ชนิดไฟล์ตาม mime / นามสกุล (ตรงกับฝั่งเดสก์ท็อป) */
enum class Kind { IMAGE, VIDEO, AUDIO, OTHER }

private val IMAGE_EXT = setOf("jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif")
private val VIDEO_EXT = setOf("mp4", "m4v", "mov", "mkv", "webm", "3gp", "avi")
private val AUDIO_EXT = setOf("mp3", "m4a", "aac", "wav", "ogg", "opus", "flac")

fun kindOf(name: String, mime: String?): Kind {
    val m = mime ?: ""
    val ext = name.substringAfterLast('.', "").lowercase()
    return when {
        m.startsWith("image/") || ext in IMAGE_EXT -> Kind.IMAGE
        m.startsWith("video/") || ext in VIDEO_EXT -> Kind.VIDEO
        m.startsWith("audio/") || ext in AUDIO_EXT -> Kind.AUDIO
        else -> Kind.OTHER
    }
}

/** ให้ MediaMetadataRetriever / MediaPlayer อ่านไฟล์ในตู้โดยถอดรหัสในหน่วยความจำ – ไม่มีไฟล์ถอดรหัสบนดิสก์ */
class VaultDataSource(private val reader: DecryptedReader) : MediaDataSource() {
    override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
        if (size == 0) return 0
        return reader.readAt(position, buffer, offset, size)
    }
    override fun getSize(): Long = reader.size
    override fun close() = reader.close()
}

object Media {
    const val THUMB = 320
    const val VIEW_MAX = 2560
    const val MAX_IMAGE_BYTES = 80L * 1024 * 1024

    /** ถอดรูปจากตู้ (ย่อให้ด้านยาวไม่เกิน maxSide) + หมุนตาม EXIF */
    fun decodeImage(vault: Vault, fid: String, maxSide: Int): Bitmap? {
        val size = vault.entry(fid)["size"].let { (it as? Number)?.toLong() ?: 0L }
        if (size > MAX_IMAGE_BYTES) return null
        vault.openReader(fid).use { r ->
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeStream(r.asInputStream(), null, bounds)
            if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
            var sample = 1
            while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= maxSide) sample *= 2
            r.pos = 0
            val bmp = BitmapFactory.decodeStream(r.asInputStream(), null,
                BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
            r.pos = 0
            val orient = try {
                ExifInterface(r.asInputStream()).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
            } catch (e: Exception) { ExifInterface.ORIENTATION_NORMAL }
            val scaled = fit(bmp, maxSide)
            return rotate(scaled, orient)
        }
    }

    private fun fit(b: Bitmap, maxSide: Int): Bitmap {
        val big = maxOf(b.width, b.height)
        if (big <= maxSide) return b
        val s = maxSide.toFloat() / big
        val out = Bitmap.createScaledBitmap(b, maxOf(1, (b.width * s).toInt()), maxOf(1, (b.height * s).toInt()), true)
        if (out !== b) b.recycle()
        return out
    }

    private fun rotate(b: Bitmap, orient: Int): Bitmap {
        val m = Matrix()
        when (orient) {
            ExifInterface.ORIENTATION_ROTATE_90 -> m.postRotate(90f)
            ExifInterface.ORIENTATION_ROTATE_180 -> m.postRotate(180f)
            ExifInterface.ORIENTATION_ROTATE_270 -> m.postRotate(270f)
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> m.postScale(-1f, 1f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> m.postScale(1f, -1f)
            ExifInterface.ORIENTATION_TRANSPOSE -> { m.postRotate(90f); m.postScale(-1f, 1f) }
            ExifInterface.ORIENTATION_TRANSVERSE -> { m.postRotate(270f); m.postScale(-1f, 1f) }
            else -> return b
        }
        val out = Bitmap.createBitmap(b, 0, 0, b.width, b.height, m, true)
        if (out !== b) b.recycle()
        return out
    }

    /** ภาพย่อ: อ่านจากตู้ถ้ามี ไม่งั้นสร้างในหน่วยความจำแล้วเก็บแบบเข้ารหัส (.bst) – เหมือนเดสก์ท็อป */
    fun thumb(vault: Vault, fid: String, name: String, mime: String?): Pair<Bitmap, Double?>? {
        vault.readThumb(fid)?.let { jpeg ->
            val dur = readComment(jpeg)?.takeIf { it.startsWith("dur=") }?.substring(4)?.toDoubleOrNull()
            val b = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size)
            java.util.Arrays.fill(jpeg, 0)
            if (b != null) return b to dur
        }
        val made: Pair<Bitmap, Double?> = when (kindOf(name, mime)) {
            Kind.IMAGE -> (decodeImage(vault, fid, THUMB * 2) ?: return null).let { fit(it, THUMB * 2) to null }
            Kind.VIDEO -> videoFrame(vault, fid) ?: return null
            else -> return null
        }
        val jpeg = encodeJpeg(made.first, made.second?.let { "dur=" + String.format(java.util.Locale.US, "%.2f", it) })
        try { vault.saveThumb(fid, jpeg) } catch (_: Exception) {}
        java.util.Arrays.fill(jpeg, 0)
        return made
    }

    private fun videoFrame(vault: Vault, fid: String): Pair<Bitmap, Double?>? {
        val mmr = MediaMetadataRetriever()
        val src = VaultDataSource(vault.openReader(fid))
        try {
            mmr.setDataSource(src)
            val durMs = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0L
            val at = if (durMs > 3000) 1_000_000L else 0L
            val frame = mmr.getFrameAtTime(at, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                ?: mmr.getFrameAtTime(0) ?: return null
            return fit(frame, THUMB * 2) to durMs / 1000.0
        } catch (e: Exception) {
            return null
        } finally {
            try { mmr.release() } catch (_: Exception) {}
            try { src.close() } catch (_: Exception) {}
        }
    }

    /** JPEG + COM segment (เช่น dur=12.34) ต่อหลัง SOI */
    fun encodeJpeg(b: Bitmap, comment: String?): ByteArray {
        val flat = if (b.hasAlpha()) {
            Bitmap.createBitmap(b.width, b.height, Bitmap.Config.ARGB_8888).also {
                val c = Canvas(it); c.drawColor(Color.rgb(37, 41, 53)); c.drawBitmap(b, 0f, 0f, null)
            }
        } else b
        val bos = ByteArrayOutputStream()
        flat.compress(Bitmap.CompressFormat.JPEG, 82, bos)
        if (flat !== b) flat.recycle()
        val raw = bos.toByteArray()
        if (comment == null || raw.size < 2) return raw
        val c = comment.toByteArray(Charsets.US_ASCII)
        val len = c.size + 2
        val seg = byteArrayOf(0xFF.toByte(), 0xFE.toByte(), (len shr 8).toByte(), (len and 0xFF).toByte()) + c
        return raw.copyOfRange(0, 2) + seg + raw.copyOfRange(2, raw.size)
    }

    fun readComment(jpeg: ByteArray): String? {
        var i = 2
        while (i + 4 <= jpeg.size && jpeg[i] == 0xFF.toByte()) {
            val marker = jpeg[i + 1].toInt() and 0xFF
            val len = ((jpeg[i + 2].toInt() and 0xFF) shl 8) or (jpeg[i + 3].toInt() and 0xFF)
            if (marker == 0xFE && i + 2 + len <= jpeg.size) return String(jpeg, i + 4, len - 2, Charsets.US_ASCII)
            if (marker == 0xDA || len < 2) return null
            i += 2 + len
        }
        return null
    }

    fun fmtDuration(sec: Double): String {
        val s = sec.toLong()
        return if (s >= 3600) String.format(java.util.Locale.US, "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
        else String.format(java.util.Locale.US, "%d:%02d", s / 60, s % 60)
    }

    fun fmtSize(n: Long): String = when {
        n >= 1L shl 30 -> String.format(java.util.Locale.US, "%.2f GB", n / 1073741824.0)
        n >= 1L shl 20 -> String.format(java.util.Locale.US, "%.1f MB", n / 1048576.0)
        n >= 1L shl 10 -> String.format(java.util.Locale.US, "%.0f KB", n / 1024.0)
        else -> "$n B"
    }
}
