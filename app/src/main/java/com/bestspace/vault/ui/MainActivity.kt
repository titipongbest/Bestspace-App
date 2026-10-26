package com.bestspace.vault.ui

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val model: VaultModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        // FLAG_SECURE: ห้ามแคปหน้าจอ/อัดหน้าจอ และภาพในหน้า "แอปล่าสุด" เป็นสีดำ
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        super.onCreate(savedInstanceState)
        setContent { BestSpaceTheme { App(model) } }

        // ล็อคอัตโนมัติเมื่อไม่มีการใช้งานนาน
        lifecycleScope.launch {
            while (true) {
                delay(10_000)
                if (model.vault.isUnlocked && System.currentTimeMillis() - model.lastTouch > IDLE_MS)
                    model.requestLock("ล็อคอัตโนมัติ – ไม่มีการใช้งาน ${IDLE_MS / 60000} นาที")
            }
        }
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        model.lastTouch = System.currentTimeMillis()
    }

    /** ออกจากแอป / ปิดจอ / สลับแอป → ล็อคทันที (ยกเว้นตอนเปิดหน้าต่างเลือกไฟล์ของระบบ) */
    override fun onStop() {
        super.onStop()
        if (!model.suppressLock && !isChangingConfigurations) model.requestLock(null)
    }

    override fun onStart() {
        super.onStart()
        model.suppressLock = false
    }

    companion object { const val IDLE_MS = 3 * 60 * 1000L }
}
