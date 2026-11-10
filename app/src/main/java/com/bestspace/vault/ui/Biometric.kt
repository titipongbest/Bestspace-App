package com.bestspace.vault.ui

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyPermanentlyInvalidatedException
import android.security.keystore.KeyProperties
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import com.bestspace.vault.core.Crypto
import kotlinx.coroutines.suspendCancellableCoroutine
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlin.coroutines.resume

/**
 * ลายนิ้วมือ (BiometricPrompt, เฉพาะ biometric แบบ "Strong" ของเครื่อง)
 *
 * ตู้: master key ของตู้ถูกห่อด้วยกุญแจ AES-256-GCM ใน Android Keystore ที่
 *   • ใช้ได้เฉพาะหลังสแกนนิ้วผ่าน ทุกครั้ง (setUserAuthenticationRequired, ไม่มีช่วงเวลาค้าง)
 *   • ถูกยกเลิกถาวรเมื่อมีการเพิ่ม/ลบลายนิ้วมือในเครื่อง (setInvalidatedByBiometricEnrollment)
 *   • อยู่ในฮาร์ดแวร์ของเครื่อง ดึงออกไม่ได้ – คัดลอกโฟลเดอร์ตู้/ข้อมูลแอปไปเครื่องอื่นก็ใช้ไม่ได้
 * โน้ต: แค่ยืนยันตัวตนด้วยลายนิ้วมือแทน PIN (ไม่มีความลับให้ห่อ)
 */
object Bio {
    private const val ALIAS = "bestspace_bio_vault_v1"
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("bio", Context.MODE_PRIVATE)
    private fun slot(dir: File) = "v_" + Crypto.hex(Crypto.sha256(dir.absolutePath.toByteArray())).take(32)

    fun available(ctx: Context): Boolean =
        BiometricManager.from(ctx).canAuthenticate(BIOMETRIC_STRONG) == BiometricManager.BIOMETRIC_SUCCESS

    // ---------------------------------------------------------------- Keystore
    private fun keyStore() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun newKey(): SecretKey {
        val b = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .setUserAuthenticationRequired(true)
            .setInvalidatedByBiometricEnrollment(true)
        if (Build.VERSION.SDK_INT >= 30) b.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG)
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run { init(b.build()); generateKey() }
    }

    /** cipher สำหรับห่อ master key ตอนเปิดใช้ (กุญแจเสีย/ถูกยกเลิก → สร้างใหม่) */
    fun encryptCipher(): Cipher {
        val ks = keyStore()
        fun attempt(k: SecretKey) = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, k) }
        val existing = ks.getKey(ALIAS, null) as? SecretKey
        if (existing != null) {
            try { return attempt(existing) } catch (_: KeyPermanentlyInvalidatedException) { ks.deleteEntry(ALIAS) }
        }
        return attempt(newKey())
    }

    /** cipher สำหรับแกะ master key – โยน KeyPermanentlyInvalidatedException ถ้าลายนิ้วมือในเครื่องเปลี่ยน */
    fun decryptCipher(iv: ByteArray): Cipher {
        val k = keyStore().getKey(ALIAS, null) as? SecretKey ?: throw KeyPermanentlyInvalidatedException()
        return Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, k, GCMParameterSpec(128, iv)) }
    }

    // ---------------------------------------------------------------- ตู้ที่เปิดใช้ลายนิ้วมือ
    class Entry(val iv: ByteArray, val ct: ByteArray, val tag: String)

    fun enrolled(ctx: Context, dir: File): Boolean = load(ctx, dir) != null

    fun load(ctx: Context, dir: File): Entry? = try {
        prefs(ctx).getString(slot(dir), null)?.split(':')?.takeIf { it.size == 3 }?.let {
            Entry(Crypto.unb64(it[0]), Crypto.unb64(it[1]), it[2])
        }
    } catch (_: Exception) { null }

    fun save(ctx: Context, dir: File, iv: ByteArray, ct: ByteArray, tag: String) {
        prefs(ctx).edit().putString(slot(dir), Crypto.b64(iv) + ":" + Crypto.b64(ct) + ":" + tag).commit()
    }

    fun clear(ctx: Context, dir: File) { prefs(ctx).edit().remove(slot(dir)).commit() }

    // ---------------------------------------------------------------- prompt
    sealed class Result {
        class Ok(val cipher: Cipher?) : Result()
        object Cancelled : Result()
        class Error(val msg: String) : Result()
    }

    suspend fun prompt(act: FragmentActivity, title: String, subtitle: String?, negative: String,
                       cipher: Cipher?): Result = suspendCancellableCoroutine { cont ->
        val p = BiometricPrompt(act, ContextCompat.getMainExecutor(act), object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(r: BiometricPrompt.AuthenticationResult) {
                if (cont.isActive) cont.resume(Result.Ok(r.cryptoObject?.cipher))
            }
            override fun onAuthenticationError(code: Int, msg: CharSequence) {
                if (!cont.isActive) return
                cont.resume(when (code) {
                    BiometricPrompt.ERROR_NEGATIVE_BUTTON, BiometricPrompt.ERROR_USER_CANCELED,
                    BiometricPrompt.ERROR_CANCELED -> Result.Cancelled
                    else -> Result.Error(msg.toString())
                })
            }
        })
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle(title)
            .apply { if (subtitle != null) setSubtitle(subtitle) }
            .setNegativeButtonText(negative)
            .setAllowedAuthenticators(BIOMETRIC_STRONG)
            .setConfirmationRequired(false)
            .build()
        if (cipher != null) p.authenticate(info, BiometricPrompt.CryptoObject(cipher)) else p.authenticate(info)
        cont.invokeOnCancellation { try { p.cancelAuthentication() } catch (_: Exception) {} }
    }
}
