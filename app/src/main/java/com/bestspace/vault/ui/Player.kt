package com.bestspace.vault.ui

import android.content.Context
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import com.bestspace.vault.core.DecryptedReader
import java.io.IOException
import java.util.concurrent.atomic.AtomicReference

/** ถือ DecryptedReader ร่วมกันตลอดการเล่นวิดีโอ 1 คลิป เพื่อไม่ให้การ seek แต่ละครั้งต้องเปิด PFD / ยิง HEAD ใหม่บนคลาวด์
 *  - abort() ไม่รอ lock → ปิด PFD ทันทีเพื่อปลดบล็อก Os.pread ทำให้กดย้อนกลับ/ปิดหน้าจอได้ทันทีไม่ค้าง ANR */
internal class SharedVaultReader(
    private val opener: () -> DecryptedReader,
    private val isRemote: Boolean,
) {
    private val readerRef = AtomicReference<DecryptedReader?>(null)
    private val openLock = Any()
    @Volatile private var released = false

    fun acquire(): DecryptedReader {
        if (released) throw IOException("ปิดตัวเล่นแล้ว")
        readerRef.get()?.let { return it }
        synchronized(openLock) {
            if (released) throw IOException("ปิดตัวเล่นแล้ว")
            readerRef.get()?.let { return it }
            val r = opener()
            if (released) {
                try { r.abort() } catch (_: Exception) {}
                try { r.close() } catch (_: Exception) {}
                throw IOException("ปิดตัวเล่นแล้ว")
            }
            readerRef.set(r)
            return r
        }
    }

    fun reopenAfterError(): DecryptedReader {
        if (released) throw IOException("ปิดตัวเล่นแล้ว")
        synchronized(openLock) {
            if (released) throw IOException("ปิดตัวเล่นแล้ว")
            val old = readerRef.getAndSet(null)
            try { old?.abort() } catch (_: Exception) {}
            try { old?.close() } catch (_: Exception) {}
            val r = opener()
            if (released) {
                try { r.abort() } catch (_: Exception) {}
                try { r.close() } catch (_: Exception) {}
                throw IOException("ปิดตัวเล่นแล้ว")
            }
            readerRef.set(r)
            return r
        }
    }

    fun readAt(pos: Long, buf: ByteArray, off: Int, len: Int): Int {
        if (released) throw IOException("ปิดตัวเล่นแล้ว")
        var r = acquire()
        return try {
            r.readAt(pos, buf, off, len)
        } catch (e: IOException) {
            if (!isRemote || released) throw e
            r = reopenAfterError()
            r.readAt(pos, buf, off, len)
        }
    }

    /** เรียกบน Main Thread ได้ทันทีโดยไม่บล็อก: ตัด PFD ที่ค้างอยู่ให้หลุดก่อนเรียก exo.release() */
    fun abort() {
        released = true
        try { readerRef.get()?.abort() } catch (_: Exception) {}
    }

    /** ปิดและทับศูนย์คีย์/บัฟเฟอร์ในเธรดพื้นหลังหลัง exo.release() */
    fun closeFinal() {
        released = true
        val r = readerRef.getAndSet(null)
        try { r?.abort() } catch (_: Exception) {}
        try { r?.close() } catch (_: Exception) {}
    }
}

/** ส่งข้อมูลวิดีโอ/เสียงจากตู้ให้ ExoPlayer: ถอดรหัสทีละก้อนในหน่วยความจำ ไม่มีไฟล์ถอดรหัสลงดิสก์
 *  (ไม่ใช้ cache ของ ExoPlayer, บัฟเฟอร์อยู่ในหน่วยความจำเท่านั้น) */
@OptIn(UnstableApi::class)
class VaultExoSource private constructor(
    private val shared: SharedVaultReader,
    private val isRemote: Boolean,
) : BaseDataSource(isRemote) {
    constructor(opener: () -> DecryptedReader, isRemote: Boolean = false) :
        this(SharedVaultReader(opener, isRemote), isRemote)

    internal constructor(shared: SharedVaultReader, isRemote: Boolean, @Suppress("UNUSED_PARAMETER") tag: Unit) :
        this(shared, isRemote)

    private var uri: Uri? = null
    private var pos = 0L
    private var left = 0L
    private var opened = false

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        transferInitializing(dataSpec)
        val r = try {
            shared.acquire()
        } catch (e: IOException) {
            if (!isRemote) throw e
            shared.reopenAfterError()
        }
        pos = dataSpec.position
        if (pos > r.size) throw DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
        left = if (dataSpec.length != C.LENGTH_UNSET.toLong()) minOf(dataSpec.length, r.size - pos) else r.size - pos
        opened = true
        transferStarted(dataSpec)
        return left
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (left <= 0L) return C.RESULT_END_OF_INPUT
        val n = shared.readAt(pos, buffer, offset, minOf(length.toLong(), left).toInt())
        if (n <= 0) return C.RESULT_END_OF_INPUT
        pos += n; left -= n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = uri

    override fun close() {
        uri = null
        if (opened) { opened = false; transferEnded() }
    }
}

class VaultPlayer(
    val exo: ExoPlayer,
    private val abortReader: () -> Unit,
    val closeReader: () -> Unit,
) {
    private val released = java.util.concurrent.atomic.AtomicBoolean(false)

    fun release() {
        if (!released.compareAndSet(false, true)) return
        // 1) ปลดบล็อก PFD ทันทีแบบไม่รอ lock ก่อนปล่อย ExoPlayer → กดย้อนกลับไม่ค้าง/ไม่ ANR
        try { abortReader() } catch (_: Exception) {}
        // 2) ปล่อย ExoPlayer บน Main Thread (จำกัด timeout ไว้ 400ms แล้ว)
        try { exo.release() } catch (_: Exception) {}
        // 3) ปิดและทับศูนย์บัฟเฟอร์ในเธรดพื้นหลัง
        Thread { try { closeReader() } catch (_: Exception) {} }.start()
    }
}

object PlayerFactory {
    @OptIn(UnstableApi::class)
    fun create(ctx: Context, fid: String, isRemote: Boolean = false, opener: () -> DecryptedReader): VaultPlayer {
        val shared = SharedVaultReader(opener, isRemote)
        val builder = ExoPlayer.Builder(ctx)
            .setReleaseTimeoutMs(400L)
        if (isRemote) {
            // โหลดเผื่อล่วงหน้าในหน่วยความจำแบบ YouTube (ไม่เขียนไฟล์ถอดรหัสลงดิสก์):
            // - เริ่มเล่นไว (0.5 วิ) แล้วโหลดเผื่อต่อ 60–120 วิ (โหลดต่อแม้กดหยุดชั่วคราว)
            // - เก็บบัฟเฟอร์ย้อนหลัง 15 วิ (กดย้อน 5/10 วิได้ทันทีไม่ต้องโหลดจากคลาวด์ซ้ำ)
            // - จำกัด RAM สูงสุดตามขนาด heap ของเครื่อง (24–64 MiB) เพื่อกัน OOM
            val am = ctx.getSystemService(Context.ACTIVITY_SERVICE) as? android.app.ActivityManager
            val memClassMb = am?.memoryClass ?: 256
            val targetBytes = (memClassMb.toLong() * 1024L * 1024L / 6L)
                .coerceIn(24L * 1024L * 1024L, 64L * 1024L * 1024L)
                .toInt()
            builder.setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(
                        /* minBufferMs = */ 60_000,
                        /* maxBufferMs = */ 120_000,
                        /* bufferForPlaybackMs = */ 500,
                        /* bufferForPlaybackAfterRebufferMs = */ 1_500,
                    )
                    .setBackBuffer(/* backBufferDurationMs = */ 15_000, /* retainBackBufferFromKeyframe = */ true)
                    .setTargetBufferBytes(targetBytes)
                    .setPrioritizeTimeOverSizeThresholds(false)
                    .build()
            )
        }
        val p = builder.build()
        p.setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA)
            .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(), true)
        val factory = DataSource.Factory { VaultExoSource(shared, isRemote, Unit) }
        val src = ProgressiveMediaSource.Factory(factory).createMediaSource(MediaItem.fromUri("bestspace://file/$fid"))
        p.setMediaSource(src)
        p.prepare()
        return VaultPlayer(p, abortReader = { shared.abort() }, closeReader = { shared.closeFinal() })
    }
}
