package com.bestspace.vault.ui

import android.content.Context
import android.view.HapticFeedbackConstants
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Backspace
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ContentPaste
import androidx.compose.material.icons.filled.Fingerprint
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material.icons.filled.Password
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.bestspace.vault.core.Crypto
import com.bestspace.vault.core.PinLock
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * รหัสล็อคหน้าโน้ต – เก็บใน SharedPreferences ของแอป (ไม่ถูกสำรองขึ้นคลาวด์ – ดู data_extraction_rules)
 * เก็บเฉพาะ salt + ค่า scrypt ของรหัส ไม่มีรหัสจริง • ตัวนับรหัสผิดเก็บลงดิสก์ (ปิดแอปแล้วไม่รีเซ็ต)
 */
object NotesLockStore {
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("notes_lock", Context.MODE_PRIVATE)

    fun isSet(ctx: Context): Boolean = load(ctx) != null

    fun load(ctx: Context): PinLock.Stored? = try {
        val p = prefs(ctx)
        val s = p.getString("salt", null); val h = p.getString("hash", null)
        if (s == null || h == null) null else PinLock.Stored(Crypto.unb64(s), Crypto.unb64(h))
    } catch (_: Exception) { null }

    fun save(ctx: Context, s: PinLock.Stored) {
        val bio = bio(ctx)
        prefs(ctx).edit().clear().putString("salt", Crypto.b64(s.salt)).putString("hash", Crypto.b64(s.hash))
            .putBoolean("bio", bio).commit()
    }

    /** ใช้ลายนิ้วมือแทน PIN ได้ (ต้องตั้ง PIN ไว้ด้วยเสมอ – ใช้ตอนสแกนไม่ผ่าน/ลายนิ้วมือเปลี่ยน) */
    fun bio(ctx: Context): Boolean = prefs(ctx).getBoolean("bio", false)
    fun setBio(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("bio", on).commit() }

    fun clear(ctx: Context) { prefs(ctx).edit().clear().commit() }

    fun fails(ctx: Context): Int = prefs(ctx).getInt("fails", 0)
    fun waitUntil(ctx: Context): Long {
        val u = prefs(ctx).getLong("until", 0L)
        val max = System.currentTimeMillis() + PinLock.MAX_WAIT_MS
        if (u > max) {
            prefs(ctx).edit().putLong("until", max).commit()
            return max
        }
        return u
    }

    fun recordFail(ctx: Context) {
        val f = fails(ctx) + 1
        prefs(ctx).edit().putInt("fails", f).putLong("until", System.currentTimeMillis() + PinLock.waitMs(f)).commit()
    }

    fun recordOk(ctx: Context) { prefs(ctx).edit().remove("fails").remove("until").commit() }
}

/** ตรวจรหัสในเธรดพื้นหลัง (scrypt ใช้เวลาเสี้ยววินาที) + นับรหัสผิด */
private suspend fun checkPin(ctx: Context, pin: CharArray): Boolean = withContext(Dispatchers.Default) {
    try {
        val s = NotesLockStore.load(ctx) ?: return@withContext true
        val ok = PinLock.verify(pin, s)
        if (ok) NotesLockStore.recordOk(ctx) else NotesLockStore.recordFail(ctx)
        ok
    } finally { Crypto.wipe(pin) }
}

/** ตัวนับเวลารอหลังใส่ผิดหลายครั้ง – คืนค่าวินาทีที่เหลือ (0 = ใส่ได้) */
@Composable
private fun rememberWaitSec(ctx: Context, key: Any): Long {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var until by remember { mutableLongStateOf(0L) }
    LaunchedEffect(key) {
        until = NotesLockStore.waitUntil(ctx)
        while (System.currentTimeMillis() < until) { now = System.currentTimeMillis(); delay(500) }
        now = System.currentTimeMillis()
    }
    return ((until - now + 999) / 1000).coerceAtLeast(0)
}

/** ปุ่มตัวเลขสไตล์แอปโน้ต – ไม่เปิดคีย์บอร์ดของเครื่อง ออกแบบให้อยู่โซนนิ้วโป้งด้านล่าง */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun NotesPinPad(buf: PinBuffer, onInput: () -> Unit, onDone: () -> Unit, enabled: Boolean, maxPadHeight: Dp = 360.dp) {
    val keyboard = LocalSoftwareKeyboardController.current
    LaunchedEffect(Unit) { keyboard?.hide() }
    val view = LocalView.current
    val tap = { view.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP) }
    val tiny = maxPadHeight < 290.dp
    val dotsH = if (tiny) 28.dp else 34.dp
    val dotsGap = if (tiny) 10.dp else 18.dp
    val rowGap = if (tiny) 7.dp else 10.dp
    val colGap = if (tiny) 10.dp else 12.dp
    val keyH = ((maxPadHeight - dotsH - dotsGap - rowGap * 3) / 4).coerceIn(42.dp, 64.dp)
    val numSp = if (keyH < 50.dp) 22.sp else 26.sp
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
        // จุดแสดงจำนวนหลักที่กดแล้ว (4 หลักตายตัว)
        Row(Modifier.height(dotsH), horizontalArrangement = Arrangement.spacedBy(14.dp),
            verticalAlignment = Alignment.CenterVertically) {
            repeat(PinLock.MAX_LEN) { i ->
                val on = i < buf.length
                Box(Modifier.size(14.dp).clip(CircleShape)
                    .background(if (on) NoteColors.Accent else NoteColors.Bg)
                    .border(1.5.dp, if (on) NoteColors.Accent else NoteColors.Muted, CircleShape))
            }
        }
        Spacer(Modifier.height(dotsGap))
        val keys = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "✓")
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(rowGap)) {
            keys.chunked(3).forEach { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(colGap)) {
                    row.forEach { k ->
                        val isBack = k == "⌫"
                        val isCheck = k == "✓"
                        val on = enabled && when {
                            isBack -> buf.length > 0
                            isCheck -> buf.length >= PinLock.MIN_LEN
                            else -> buf.length < PinLock.MAX_LEN
                        }
                        Box(Modifier.weight(1f).height(keyH).shadow(1.dp, RoundedCornerShape(16.dp)).clip(RoundedCornerShape(16.dp))
                            .background(if (isCheck && on) NoteColors.Accent else NoteColors.Card)
                            .combinedClickable(enabled = on,
                                onLongClick = { if (isBack) { tap(); buf.clear(); onInput() } },
                                onClick = {
                                    tap()
                                    when {
                                        isBack -> { buf.backspace(); onInput() }
                                        isCheck -> onDone()
                                        else -> { buf.append(k[0]); onInput() }
                                    }
                                }),
                            contentAlignment = Alignment.Center) {
                            when {
                                isBack -> Icon(Icons.AutoMirrored.Filled.Backspace, "ลบ",
                                    tint = if (on) NoteColors.Fg else NoteColors.Muted, modifier = Modifier.size(24.dp))
                                isCheck -> Icon(Icons.Filled.Check, "ยืนยัน",
                                    tint = if (on) NoteColors.OnAccent else NoteColors.Muted, modifier = Modifier.size(26.dp))
                                else -> Text(k, fontSize = numSp, fontWeight = FontWeight.Medium,
                                    color = if (on) NoteColors.Fg else NoteColors.Muted)
                            }
                        }
                    }
                }
            }
        }
    }
}

/** หัว + ปุ่มตัวเลข ใช้ร่วมกันทั้งหน้าปลดล็อคและหน้าตั้งรหัส (ยึดแป้นไว้โซนนิ้วโป้งด้านล่าง) */
@Composable
private fun PinPage(
    title: String, sub: String, msg: String?, buf: PinBuffer, onInput: () -> Unit,
    onDone: () -> Unit, enabled: Boolean, onBack: (() -> Unit)? = null, bottom: @Composable () -> Unit = {},
) {
    Column(Modifier.fillMaxSize().background(NoteColors.Bg).padding(horizontal = 20.dp),
        horizontalAlignment = Alignment.CenterHorizontally) {
        Box(Modifier.fillMaxWidth().height(48.dp)) {
            if (onBack != null) IconButton(onClick = onBack, modifier = Modifier.align(Alignment.CenterStart)) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, "กลับ", tint = NoteColors.Fg)
            }
        }
        Icon(Icons.Filled.Lock, null, tint = NoteColors.Ink, modifier = Modifier.size(36.dp))
        Spacer(Modifier.height(8.dp))
        Text(title, fontSize = 21.sp, fontWeight = FontWeight.Bold, color = NoteColors.Fg, textAlign = TextAlign.Center)
        Text(sub, fontSize = 13.sp, color = NoteColors.Muted, textAlign = TextAlign.Center, modifier = Modifier.padding(top = 4.dp))
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.BottomCenter) {
            val padH = (maxHeight - 36.dp).coerceAtLeast(220.dp)
            Column(Modifier.fillMaxWidth().padding(bottom = 8.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text(msg ?: " ", fontSize = 13.sp, color = NoteColors.Danger, textAlign = TextAlign.Center,
                    modifier = Modifier.padding(bottom = 8.dp))
                NotesPinPad(buf, onInput, onDone, enabled, maxPadHeight = padH)
            }
        }
        bottom()
        Spacer(Modifier.height(12.dp))
    }
}

/** หน้าใส่รหัสก่อนเข้าหน้าโน้ต */
@Composable
fun NotesLockScreen(onUnlocked: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val pin = remember { PinBuffer(PinLock.MAX_LEN) }
    var checking by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var attempt by remember { mutableIntStateOf(0) }
    var forgot by remember { mutableStateOf(false) }
    DisposableEffect(Unit) { onDispose { pin.clear() } }
    val waitSec = rememberWaitSec(ctx, attempt)
    val act = ctx as? androidx.fragment.app.FragmentActivity
    val bio = act != null && NotesLockStore.bio(ctx) && Bio.available(ctx)
    val scan: () -> Unit = {
        if (bio && !checking) scope.launch {
            when (val r = Bio.prompt(act!!, "Note spc", "สแกนนิ้วเพื่อเปิดโน้ต", "ใช้รหัส")) {
                is Bio.Result.Ok -> { NotesLockStore.recordOk(ctx); msg = null; onUnlocked() }
                is Bio.Result.Error -> msg = r.msg
                else -> {}
            }
        }
    }
    var autoScanned by remember { mutableStateOf(false) }
    LaunchedEffect(bio) { if (bio && !autoScanned) { autoScanned = true; delay(250); scan() } }

    val go: () -> Unit = {
        if (!checking && waitSec == 0L && pin.length >= PinLock.MIN_LEN) {
            val c = pin.takeChars(); checking = true
            scope.launch {
                val ok = checkPin(ctx, c)
                checking = false
                if (ok) { msg = null; onUnlocked() }
                else {
                    val f = NotesLockStore.fails(ctx)
                    msg = if (f < PinLock.FREE_TRIES) "รหัสไม่ถูกต้อง (เหลืออีก ${PinLock.FREE_TRIES - f} ครั้งก่อนต้องรอ)"
                    else "รหัสไม่ถูกต้อง $f ครั้ง"
                    attempt++
                }
            }
        }
    }
    PinPage(
        title = "Note spc",
        sub = "ใส่รหัสเพื่อเปิดโน้ต",
        msg = if (waitSec > 0) "ใส่รหัสผิดหลายครั้ง – รออีก ${fmtWait(waitSec)}" else if (checking) "กำลังตรวจรหัส…" else msg,
        buf = pin, onInput = {}, onDone = go, enabled = !checking && waitSec == 0L,
        bottom = {
            if (bio) TextButton(onClick = scan) {
                Icon(Icons.Filled.Fingerprint, null, tint = NoteColors.Ink, modifier = Modifier.size(22.dp))
                Spacer(Modifier.width(6.dp))
                Text("ใช้ลายนิ้วมือ", color = NoteColors.Ink)
            }
            TextButton(onClick = { forgot = true }) { Text("ลืมรหัส?", color = NoteColors.Muted) }
        },
    )
    if (forgot) {
        AlertDialog(
            onDismissRequest = { forgot = false },
            title = { Text("ลืมรหัส") },
            text = { Text("รีเซ็ตได้ด้วยการลบโน้ตทั้งหมดในแอปนี้แล้วเอารหัสออก\n\nโน้ตทุกรายการจะถูกลบถาวร กู้คืนไม่ได้") },
            confirmButton = {
                TextButton(onClick = {
                    forgot = false
                    DecoyNotes.save(ctx, emptyList())
                    NotesLockStore.clear(ctx)
                    onUnlocked()
                }) { Text("ลบโน้ตทั้งหมด", color = NoteColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { forgot = false }) { Text("ยกเลิก") } },
        )
    }
}

private enum class Step { MENU, VERIFY_CHANGE, VERIFY_REMOVE, NEW, CONFIRM }

/** หน้าตั้งค่าของแอปโน้ต: ตั้ง / เปลี่ยน / ปิด รหัสล็อค */
@Composable
fun NotesSettingsScreen(onClose: () -> Unit, onLockNow: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var hasPin by remember { mutableStateOf(NotesLockStore.isSet(ctx)) }
    var clearClip by remember { mutableStateOf(ClipClearPref.enabled(ctx)) }
    var bioOn by remember { mutableStateOf(NotesLockStore.bio(ctx)) }
    var step by remember { mutableStateOf(Step.MENU) }
    val pin = remember { PinBuffer(PinLock.MAX_LEN) }
    val first = remember { PinBuffer(PinLock.MAX_LEN) }
    var msg by remember { mutableStateOf<String?>(null) }
    var info by remember { mutableStateOf<String?>(null) }
    var checking by remember { mutableStateOf(false) }
    var attempt by remember { mutableIntStateOf(0) }
    DisposableEffect(Unit) { onDispose { pin.clear(); first.clear() } }
    val waitSec = rememberWaitSec(ctx, attempt)

    fun goto(s: Step) { step = s; pin.clear(); msg = null; if (s != Step.CONFIRM) first.clear() }
    val back: () -> Unit = { if (step == Step.MENU) onClose() else goto(Step.MENU) }
    BackHandler(onBack = back)

    when (step) {
        Step.MENU -> Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).background(NoteColors.Bg)) {
            Row(Modifier.fillMaxWidth().height(56.dp).padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = onClose) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "กลับ", tint = NoteColors.Fg) }
                Text("ตั้งค่า", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = NoteColors.Fg)
            }
            Text("รหัสล็อคโน้ต", fontSize = 13.sp, color = NoteColors.Muted, modifier = Modifier.padding(start = 20.dp, top = 8.dp, bottom = 6.dp))
            Column(Modifier.padding(horizontal = 12.dp).clip(RoundedCornerShape(12.dp)).background(NoteColors.Card)) {
                if (!hasPin) {
                    SettingRow(Icons.Filled.Lock, "ตั้งรหัสล็อคโน้ต", "ต้องใส่รหัสทุกครั้งที่เปิดแอป") { goto(Step.NEW) }
                } else {
                    SettingRow(Icons.Filled.Lock, "ล็อคตอนนี้", "ปิดโน้ตจนกว่าจะใส่รหัส") { onLockNow() }
                    SettingRow(Icons.Filled.Password, "เปลี่ยนรหัส", null) { goto(Step.VERIFY_CHANGE) }
                    SettingRow(Icons.Filled.LockOpen, "ปิดรหัสล็อค", "เปิดแอปแล้วเห็นโน้ตทันที") { goto(Step.VERIFY_REMOVE) }
                    val act = ctx as? androidx.fragment.app.FragmentActivity
                    if (act != null && (bioOn || Bio.available(ctx))) {
                        SettingRow(Icons.Filled.Fingerprint, "ปลดล็อคด้วยลายนิ้วมือ",
                            if (bioOn) "เปิดอยู่ – แตะเพื่อปิด" else "ใช้ลายนิ้วมือแทนการพิมพ์รหัส") {
                            if (bioOn) { NotesLockStore.setBio(ctx, false); bioOn = false; info = "ปิดลายนิ้วมือแล้ว" }
                            else scope.launch {
                                when (val r = Bio.prompt(act, "ลายนิ้วมือ", "สแกนนิ้วเพื่อยืนยัน", "ยกเลิก")) {
                                    is Bio.Result.Ok -> { NotesLockStore.setBio(ctx, true); bioOn = true; info = "✓ เปิดโน้ตด้วยลายนิ้วมือได้แล้ว" }
                                    is Bio.Result.Error -> info = r.msg
                                    else -> {}
                                }
                            }
                        }
                    }
                }
            }
            Text(if (hasPin) "✓ เปิดใช้รหัสล็อคอยู่ • แอปล็อคเองเมื่อออกจากแอปหรือปิดจอ"
                else "ตั้งรหัสเป็นตัวเลข ${PinLock.MIN_LEN} หลัก",
                fontSize = 12.sp, color = NoteColors.Muted, modifier = Modifier.padding(start = 20.dp, end = 20.dp, top = 10.dp))
            info?.let { Text(it, fontSize = 13.sp, color = NoteColors.Ink, modifier = Modifier.padding(start = 20.dp, top = 10.dp)) }
            Text("คลิปบอร์ด", fontSize = 13.sp, color = NoteColors.Muted,
                modifier = Modifier.padding(start = 20.dp, top = 18.dp, bottom = 6.dp))
            Column(Modifier.padding(horizontal = 12.dp).clip(RoundedCornerShape(12.dp)).background(NoteColors.Card)) {
                Row(
                    Modifier.fillMaxWidth().toggleable(
                        value = clearClip,
                        role = Role.Switch,
                        onValueChange = { on ->
                            clearClip = on
                            ClipClearPref.setEnabled(ctx, on)
                        },
                    ).padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.Filled.ContentPaste, null, tint = NoteColors.Ink, modifier = Modifier.size(22.dp))
                    Spacer(Modifier.width(16.dp))
                    Column(Modifier.weight(1f)) {
                        Text("ล้างคลิปบอร์ดตอนล็อค", color = NoteColors.Fg, fontSize = 16.sp)
                        Text(
                            if (clearClip) "เปิดอยู่ – คัดลอกในตู้แล้วล็อคหรือออกจากแอป ข้อความจะถูกลบ"
                            else "ปิดอยู่ – ข้อความที่คัดลอกไว้ยังอยู่หลังล็อค",
                            color = NoteColors.Muted, fontSize = 12.sp,
                        )
                    }
                    Switch(checked = clearClip, onCheckedChange = null)
                }
            }
            Spacer(Modifier.height(12.dp))
        }

        Step.VERIFY_CHANGE, Step.VERIFY_REMOVE -> {
            val go: () -> Unit = {
                if (!checking && waitSec == 0L && pin.length >= PinLock.MIN_LEN) {
                    val c = pin.takeChars(); checking = true
                    scope.launch {
                        val ok = checkPin(ctx, c)
                        checking = false
                        when {
                            !ok -> { msg = "รหัสไม่ถูกต้อง"; attempt++ }
                            step == Step.VERIFY_REMOVE -> {
                                NotesLockStore.clear(ctx); hasPin = false; bioOn = false
                                info = "ปิดรหัสล็อคแล้ว"; goto(Step.MENU)
                            }
                            else -> goto(Step.NEW)
                        }
                    }
                }
            }
            PinPage("ใส่รหัสปัจจุบัน", if (step == Step.VERIFY_REMOVE) "เพื่อปิดรหัสล็อค" else "เพื่อเปลี่ยนรหัส",
                if (waitSec > 0) "ใส่รหัสผิดหลายครั้ง – รออีก ${fmtWait(waitSec)}" else if (checking) "กำลังตรวจรหัส…" else msg,
                pin, {}, go, !checking && waitSec == 0L, onBack = back)
        }

        Step.NEW -> PinPage("ตั้งรหัสใหม่", "ตัวเลข ${PinLock.MIN_LEN} หลัก", msg, pin, { msg = null }, {
            if (pin.length >= PinLock.MIN_LEN) {
                val c = pin.takeChars()
                try { first.clear(); c.forEach { first.append(it) } } finally { Crypto.wipe(c) }
                msg = null; step = Step.CONFIRM
            }
        }, !checking, onBack = back)

        Step.CONFIRM -> PinPage("ใส่รหัสอีกครั้ง", "เพื่อยืนยัน", if (checking) "กำลังบันทึก…" else msg, pin, { msg = null }, {
            if (!pin.matches(first)) { msg = "รหัสไม่ตรงกัน – เริ่มตั้งใหม่"; first.clear(); pin.clear(); step = Step.NEW }
            else if (!checking) {
                val c = pin.takeChars(); first.clear(); checking = true
                scope.launch {
                    val s = withContext(Dispatchers.Default) {
                        try { PinLock.create(c) } finally { Crypto.wipe(c) }
                    }
                    NotesLockStore.save(ctx, s); NotesLockStore.recordOk(ctx)
                    checking = false
                    info = if (hasPin) "✓ เปลี่ยนรหัสแล้ว" else "✓ ตั้งรหัสล็อคแล้ว"
                    hasPin = true
                    goto(Step.MENU)
                }
            }
        }, !checking, onBack = back)
    }
}

@Composable
private fun SettingRow(icon: ImageVector, title: String, sub: String?, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 16.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Icon(icon, null, tint = NoteColors.Ink, modifier = Modifier.size(22.dp))
        Spacer(Modifier.width(16.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = NoteColors.Fg, fontSize = 16.sp)
            sub?.let { Text(it, color = NoteColors.Muted, fontSize = 12.sp) }
        }
    }
}
