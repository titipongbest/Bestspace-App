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

/** ถือ DecryptedReader ร่วมกันตลอดการเล่นวิดีโอ 1 คลิป เพื่อไม่ให้การ seek แต่ละครั้งต้องเปิด PFD / ยิง HEAD ใหม่บนคลาวด์ */
internal class SharedVaultReader(
    private val opener: () -> DecryptedReader,
    private val isRemote: Boolean,
) {
    private var reader: DecryptedReader? = null
    @Volatile private var released = false

    @Synchronized
    fun acquire(): DecryptedReader {
        if (released) throw IOException("ปิดตัวเล่นแล้ว")
        reader?.let { return it }
        val r = opener()
        reader = r
        return r
    }

    @Synchronized
    fun reopenAfterError(): DecryptedReader {
        if (released) throw IOException("ปิดตัวเล่นแล้ว")
        try { reader?.close() } catch (_: Exception) {}
        reader = null
        val r = opener()
        reader = r
        return r
    }

    fun readAt(pos: Long, buf: ByteArray, off: Int, len: Int): Int {
        var r = acquire()
        return try {
            r.readAt(pos, buf, off, len)
        } catch (e: IOException) {
            if (!isRemote || released) throw e
            r = reopenAfterError()
            r.readAt(pos, buf, off, len)
        }
    }

    @Synchronized
    fun release() {
        if (released) return
        released = true
        val r = reader
        reader = null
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

class VaultPlayer(val exo: ExoPlayer, val closeReader: () -> Unit) {
    fun release() {
        try { exo.release() } catch (_: Exception) {}
        try { closeReader() } catch (_: Exception) {}
    }
}

object PlayerFactory {
    @OptIn(UnstableApi::class)
    fun create(ctx: Context, fid: String, isRemote: Boolean = false, opener: () -> DecryptedReader): VaultPlayer {
        val shared = SharedVaultReader(opener, isRemote)
        val builder = ExoPlayer.Builder(ctx)
        if (isRemote) {
            builder.setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(10_000, 30_000, 1_500, 3_000)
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
        return VaultPlayer(p) { shared.release() }
    }
}
