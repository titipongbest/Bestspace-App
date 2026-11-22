@file:OptIn(ExperimentalMaterial3Api::class)

package com.bestspace.vault.ui

import android.content.Context
import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DeleteSweep
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject

/**
 * หน้าพราง: แอปจดโน้ต/สิ่งที่ต้องทำธรรมดา ๆ
 * – แตะปุ่ม + = เพิ่มโน้ตตามปกติ
 * – แตะข้อความ "แตะ + เพื่อเพิ่มสิ่งที่ต้องทำ" รัว ๆ 4 ครั้ง = เข้าหน้ารหัสผ่านของตู้ (ไม่มีสั่น/ภาพบอกใบ้)
 * โน้ตเก็บแยกจากตู้ (SharedPreferences ของแอป) ไม่เกี่ยวกับข้อมูลที่เข้ารหัส
 */
object DecoyNotes {
    const val REVEAL_TAPS = 4
    const val REVEAL_WINDOW_MS = 1500L

    data class Note(val id: Long, val text: String, val done: Boolean)

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("notes", Context.MODE_PRIVATE)

    fun load(ctx: Context): List<Note> = try {
        val a = JSONArray(prefs(ctx).getString("items", "[]"))
        List(a.length()) { i -> a.getJSONObject(i).let { Note(it.getLong("id"), it.getString("t"), it.optBoolean("d")) } }
    } catch (_: Exception) { emptyList() }

    fun save(ctx: Context, notes: List<Note>) {
        val a = JSONArray()
        notes.forEach { a.put(JSONObject().put("id", it.id).put("t", it.text).put("d", it.done)) }
        prefs(ctx).edit().putString("items", a.toString()).commit()   // ล็อคแล้วแอปปิดตัวเอง – ต้องเขียนลงดิสก์ทันที
    }
}

/** โทนสว่างสดใสแบบแอปโน้ตทั่วไป – ไม่เหมือนหน้าตู้ (ซึ่งเป็นโทนมืด) เลย */
internal object NoteColors {
    val Bg = Color(0xFFFFF8E6)          // ครีมเหลืองอ่อน
    val Card = Color(0xFFFFFFFF)
    val Fg = Color(0xFF2E2B33)
    val Muted = Color(0xFF8D8796)
    val Accent = Color(0xFFFFC83D)      // เหลืองทานตะวัน (พื้นปุ่ม)
    val OnAccent = Color(0xFF3B2A00)
    val Ink = Color(0xFFF08A24)         // ส้มสด (ไอคอน/ตัวอักษรเน้น)
    val Danger = Color(0xFFE5484D)
}

/** ธีม Material สว่างสำหรับหน้าโน้ต (กล่องเพิ่มโน้ต/กล่องยืนยันจะเป็นโทนสว่างตามด้วย) */
@Composable
fun NotesTheme(content: @Composable () -> Unit) {
    androidx.compose.material3.MaterialTheme(
        colorScheme = androidx.compose.material3.lightColorScheme(
            primary = NoteColors.Ink, onPrimary = Color.White,
            background = NoteColors.Bg, onBackground = NoteColors.Fg,
            surface = NoteColors.Card, onSurface = NoteColors.Fg,
            surfaceVariant = NoteColors.Bg, onSurfaceVariant = NoteColors.Muted,
            surfaceContainer = NoteColors.Card, surfaceContainerHigh = NoteColors.Card,
            error = NoteColors.Danger,
        ),
        content = content,
    )
}

@Composable
fun DecoyScreen(onHold: () -> Unit, onLockNow: () -> Unit) {
    val ctx = LocalContext.current
    val notes = remember { mutableStateListOf<DecoyNotes.Note>().apply { addAll(DecoyNotes.load(ctx)) } }
    var adding by remember { mutableStateOf(false) }
    var settings by remember { mutableStateOf(false) }
    val locked = remember(settings) { NotesLockStore.isSet(ctx) }
    val hold by rememberUpdatedState(onHold)
    var tapCount by remember { mutableIntStateOf(0) }
    var lastTapMs by remember { mutableLongStateOf(0L) }
    fun persist() = DecoyNotes.save(ctx, notes.toList())

    if (settings) {
        NotesSettingsScreen(onClose = { settings = false }, onLockNow = { settings = false; onLockNow() })
        return
    }

    Box(Modifier.fillMaxSize().background(NoteColors.Bg)) {
        Column(Modifier.fillMaxSize()) {
            Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, top = 16.dp, bottom = 8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Note spc", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = NoteColors.Fg)
                    val left = notes.count { !it.done }
                    Text(if (notes.isEmpty()) "ยังไม่มีรายการ" else "เหลือ $left จาก ${notes.size} รายการ",
                        fontSize = 13.sp, color = NoteColors.Muted)
                }
                if (notes.any { it.done }) {
                    IconButton(onClick = { notes.removeAll { it.done }; persist() }) {
                        Icon(Icons.Filled.DeleteSweep, "ลบรายการที่เสร็จแล้ว", tint = NoteColors.Muted)
                    }
                }
                if (locked) IconButton(onClick = onLockNow) {
                    Icon(Icons.Filled.Lock, "ล็อคโน้ต", tint = NoteColors.Muted)
                }
                IconButton(onClick = { settings = true }) {
                    Icon(Icons.Filled.Settings, "ตั้งค่า", tint = NoteColors.Muted)
                }
            }
            if (notes.isEmpty()) {
                Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    Text(
                        "แตะ + เพื่อเพิ่มสิ่งที่ต้องทำ",
                        color = NoteColors.Muted,
                        modifier = Modifier
                            .clickable(
                                interactionSource = remember { MutableInteractionSource() },
                                indication = null,
                            ) {
                                val now = SystemClock.elapsedRealtime()
                                tapCount = if (now - lastTapMs <= DecoyNotes.REVEAL_WINDOW_MS) tapCount + 1 else 1
                                lastTapMs = now
                                if (tapCount >= DecoyNotes.REVEAL_TAPS) {
                                    tapCount = 0
                                    lastTapMs = 0L
                                    hold()
                                }
                            }
                            .padding(horizontal = 24.dp, vertical = 16.dp),
                    )
                }
            } else {
                LazyColumn(Modifier.weight(1f).fillMaxWidth(),
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(start = 12.dp, end = 12.dp, bottom = 96.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    items(notes, key = { it.id }) { n ->
                        Surface(color = NoteColors.Card, shape = RoundedCornerShape(12.dp), shadowElevation = 1.dp, modifier = Modifier.fillMaxWidth()) {
                            Row(Modifier.clickable {
                                val i = notes.indexOfFirst { it.id == n.id }
                                if (i >= 0) { notes[i] = n.copy(done = !n.done); persist() }
                            }.padding(start = 4.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                                Checkbox(checked = n.done, onCheckedChange = { c ->
                                    val i = notes.indexOfFirst { it.id == n.id }
                                    if (i >= 0) { notes[i] = n.copy(done = c); persist() }
                                }, colors = CheckboxDefaults.colors(checkedColor = NoteColors.Accent,
                                    checkmarkColor = NoteColors.OnAccent, uncheckedColor = NoteColors.Muted))
                                Text(n.text, Modifier.weight(1f).padding(vertical = 12.dp),
                                    color = if (n.done) NoteColors.Muted else NoteColors.Fg,
                                    textDecoration = if (n.done) TextDecoration.LineThrough else null)
                                IconButton(onClick = { notes.removeAll { it.id == n.id }; persist() }) {
                                    Icon(Icons.Filled.Close, "ลบ", tint = NoteColors.Muted, modifier = Modifier.size(18.dp))
                                }
                            }
                        }
                    }
                }
            }
        }

        // ปุ่มเพิ่มโน้ต – แตะ = เพิ่มโน้ตตามปกติ
        Box(
            Modifier.align(Alignment.BottomEnd).padding(20.dp).size(60.dp)
                .shadow(6.dp, CircleShape).clip(CircleShape).background(NoteColors.Accent, CircleShape)
                .clickable { adding = true },
            contentAlignment = Alignment.Center,
        ) {
            Icon(Icons.Filled.Add, "เพิ่มโน้ต", tint = NoteColors.OnAccent, modifier = Modifier.size(28.dp))
        }
    }

    if (adding) {
        var text by remember { mutableStateOf("") }
        val add: () -> Unit = {
            val t = text.trim()
            if (t.isNotEmpty()) {
                notes.add(0, DecoyNotes.Note(System.currentTimeMillis(), t, false)); persist()
            }
            adding = false
        }
        AlertDialog(
            onDismissRequest = { adding = false },
            title = { Text("โน้ตใหม่") },
            text = {
                Column {
                    IncognitoField(text, { text = it }, "สิ่งที่ต้องทำ", Modifier.fillMaxWidth(), autoFocus = true, onDone = add,
                        textColor = NoteColors.Fg, labelColor = NoteColors.Muted)
                    Spacer(Modifier.height(4.dp))
                }
            },
            confirmButton = {
                Button(onClick = add, colors = ButtonDefaults.buttonColors(containerColor = NoteColors.Accent,
                    contentColor = NoteColors.OnAccent)) { Text("เพิ่ม") }
            },
            dismissButton = { TextButton(onClick = { adding = false }) { Text("ยกเลิก") } },
        )
    }
}
