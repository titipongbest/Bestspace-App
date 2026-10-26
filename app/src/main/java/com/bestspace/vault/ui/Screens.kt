@file:OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)

package com.bestspace.vault.ui

import android.graphics.Bitmap
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Audiotrack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.CreateNewFolder
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayCircle
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private val Accent = Color(0xFF5B8CFF)
private val Bg = Color(0xFF14161C)
private val Tile = Color(0xFF252935)

@Composable
fun BestSpaceTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Accent, onPrimary = Color.White, background = Bg, surface = Bg,
            surfaceVariant = Tile, secondaryContainer = Color(0xFF2E3A5C),
        ),
        content = content,
    )
}

@Composable
fun App(model: VaultModel) {
    val snack = remember { SnackbarHostState() }
    LaunchedEffect(model.notice) {
        val n = model.notice ?: return@LaunchedEffect
        snack.showSnackbar(n, withDismissAction = true, duration = SnackbarDuration.Long)
        model.notice = null
    }
    Scaffold(
        snackbarHost = { SnackbarHost(snack) },
        containerColor = Bg,
    ) { pad ->
        Box(Modifier.fillMaxSize().padding(pad)) {
            when (val s = model.screen) {
                Screen.Setup -> SetupScreen(model)
                Screen.Unlock -> UnlockScreen(model)
                Screen.Gallery -> GalleryScreen(model)
                is Screen.Viewer -> ViewerScreen(model, s)
            }
            model.busy?.let { BusyOverlay(it, model.progress) }
        }
    }
    model.error?.let { msg ->
        AlertDialog(
            onDismissRequest = { model.error = null },
            confirmButton = { TextButton(onClick = { model.error = null }) { Text("ตกลง") } },
            title = { Text("แจ้งเตือน") },
            text = { Text(msg) },
        )
    }
    if (model.askBackupKey) KeyBackupDialog(model)
}

@Composable
private fun BusyOverlay(label: String, progress: Float) {
    Box(
        Modifier.fillMaxSize().background(Color(0xCC000000))
            .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {},
        contentAlignment = Alignment.Center,
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.padding(32.dp)) {
            if (progress >= 0f) LinearProgressIndicator(progress = { progress.coerceIn(0f, 1f) }, modifier = Modifier.width(220.dp))
            else CircularProgressIndicator()
            Spacer(Modifier.height(16.dp))
            Text(label, color = Color.White, textAlign = TextAlign.Center)
        }
    }
}

/** ตั้งค่าตัวกันล็อคก่อนเปิดหน้าต่างของระบบ (ตัวเลือกไฟล์ทำให้แอปหยุดชั่วคราว) */
private fun VaultModel.external(block: () -> Unit) {
    suppressLock = true
    try { block() } catch (e: Exception) { suppressLock = false; error = "เปิดหน้าต่างเลือกไฟล์ไม่ได้: ${e.message}" }
}

// ====================================================================== ตั้งค่าตู้ใหม่
@Composable
private fun SetupScreen(model: VaultModel) {
    var p1 by remember { mutableStateOf("") }
    var p2 by remember { mutableStateOf("") }
    var useKey by remember { mutableStateOf(true) }
    val zip = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { u ->
        model.suppressLock = false; u?.let { model.importBackupZip(it) }
    }
    val tree = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { u ->
        model.suppressLock = false; u?.let { model.importVaultTree(it) }
    }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).imePadding().padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Spacer(Modifier.height(32.dp))
        Icon(Icons.Filled.Lock, null, tint = Accent, modifier = Modifier.size(56.dp))
        Text("BestSpace", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color.White)
        Text("สร้างตู้เข้ารหัสใหม่", color = Color.Gray)
        Spacer(Modifier.height(24.dp))
        PasswordField(p1, { p1 = it }, "รหัสผ่าน (อย่างน้อย 8 ตัว)")
        Spacer(Modifier.height(8.dp))
        PasswordField(p2, { p2 = it }, "ยืนยันรหัสผ่าน")
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) {
            Checkbox(useKey, { useKey = it })
            Text("ใช้ไฟล์กุญแจด้วย (แนะนำ) – คนที่ได้ตู้ไปแต่ไม่มีไฟล์กุญแจจะเดารหัสไม่ได้", color = Color.LightGray, fontSize = 14.sp)
        }
        val err = when {
            p1.isNotEmpty() && p1.length < 8 -> "รหัสผ่านสั้นเกินไป"
            p2.isNotEmpty() && p1 != p2 -> "รหัสผ่านไม่ตรงกัน"
            else -> null
        }
        err?.let { Text(it, color = Color(0xFFFF7070), modifier = Modifier.padding(top = 4.dp)) }
        Spacer(Modifier.height(16.dp))
        Button(
            onClick = {
                val pw = p1.toCharArray(); p1 = ""; p2 = ""
                model.create(pw, useKey)
            },
            enabled = err == null && p1.length >= 8 && p1 == p2 && model.busy == null,
            modifier = Modifier.fillMaxWidth().height(52.dp),
        ) { Text("สร้างตู้") }
        Text(
            "จำรหัสผ่านให้ดี – ไม่มีทางกู้คืนได้ถ้าลืม",
            color = Color.Gray, fontSize = 13.sp, modifier = Modifier.padding(top = 8.dp),
        )
        Spacer(Modifier.height(32.dp))
        Text("หรือย้ายตู้เดิมมาจากเครื่องอื่น", color = Color.LightGray)
        Spacer(Modifier.height(8.dp))
        OutlinedButton(onClick = { model.external { zip.launch(arrayOf("application/zip", "application/octet-stream", "*/*")) } },
            modifier = Modifier.fillMaxWidth()) { Text("นำเข้าตู้จากไฟล์สำรอง (.zip)") }
        OutlinedButton(onClick = { model.external { tree.launch(null) } },
            modifier = Modifier.fillMaxWidth()) { Text("นำเข้าตู้จากโฟลเดอร์ .bestspace") }
    }
}

@Composable
private fun PasswordField(value: String, onChange: (String) -> Unit, label: String, onDone: (() -> Unit)? = null) {
    var show by remember { mutableStateOf(false) }
    OutlinedTextField(
        value = value, onValueChange = onChange, label = { Text(label) }, singleLine = true,
        visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password,
            imeAction = if (onDone != null) ImeAction.Done else ImeAction.Next),
        keyboardActions = KeyboardActions(onDone = { onDone?.invoke() }),
        trailingIcon = {
            IconButton(onClick = { show = !show }) {
                Icon(if (show) Icons.Filled.VisibilityOff else Icons.Filled.Visibility, "แสดงรหัส")
            }
        },
        modifier = Modifier.fillMaxWidth(),
    )
}

// ====================================================================== ปลดล็อค
@Composable
private fun UnlockScreen(model: VaultModel) {
    var pw by remember { mutableStateOf("") }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(model.waitUntil) {
        while (System.currentTimeMillis() < model.waitUntil) { now = System.currentTimeMillis(); delay(500) }
        now = System.currentTimeMillis()
    }
    val needKey = remember(model.keyfileMissing, model.busy) {
        model.keyfileMissing || (model.vault.needsKeyfile() && model.vault.keyfileFor() == null)
    }
    val keyPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { u ->
        model.suppressLock = false; u?.let { model.importKeyfile(it) }
    }
    val waitSec = ((model.waitUntil - now + 999) / 1000).coerceAtLeast(0)
    val go = {
        if (pw.isNotEmpty() && waitSec == 0L && model.busy == null) {
            val c = pw.toCharArray(); pw = ""
            model.unlock(c)
        }
    }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).imePadding().padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Spacer(Modifier.height(64.dp))
        Icon(Icons.Filled.Lock, null, tint = Accent, modifier = Modifier.size(64.dp))
        Text("BestSpace", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color.White)
        Text("ตู้ถูกล็อคอยู่", color = Color.Gray)
        Spacer(Modifier.height(32.dp))
        if (needKey) {
            Text("ตู้นี้ต้องใช้ไฟล์กุญแจ (bestspace.key) แต่ยังไม่มีในแอป", color = Color(0xFFFFC060), textAlign = TextAlign.Center)
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = { model.external { keyPicker.launch(arrayOf("*/*")) } }, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Filled.Key, null); Spacer(Modifier.width(8.dp)); Text("นำเข้าไฟล์กุญแจ")
            }
            Spacer(Modifier.height(16.dp))
        }
        PasswordField(pw, { pw = it }, "รหัสผ่าน", onDone = go)
        Spacer(Modifier.height(16.dp))
        Button(onClick = go, enabled = pw.isNotEmpty() && waitSec == 0L && model.busy == null,
            modifier = Modifier.fillMaxWidth().height(52.dp)) {
            Text(if (waitSec > 0) "รออีก ${waitSec} วินาที" else "ปลดล็อค")
        }
    }
}

@Composable
private fun KeyBackupDialog(model: VaultModel) {
    val saver = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { u ->
        model.suppressLock = false
        if (u != null) { model.askBackupKey = false; model.exportKeyfile(u) }
    }
    AlertDialog(
        onDismissRequest = {},
        title = { Text("สำรองไฟล์กุญแจ") },
        text = {
            Text("ตู้นี้ใช้ไฟล์กุญแจ ถ้าแอปถูกลบหรือเปลี่ยนมือถือ จะเปิดตู้ไม่ได้อีกเลยหากไม่มีไฟล์นี้\n\n" +
                "บันทึกไว้ที่ปลอดภัย แยกจากไฟล์สำรองตู้ (เช่น แฟลชไดรฟ์ หรือคอมของคุณ)")
        },
        confirmButton = { Button(onClick = { model.external { saver.launch("bestspace.key") } }) { Text("บันทึกไฟล์กุญแจ") } },
        dismissButton = { TextButton(onClick = { model.askBackupKey = false }) { Text("ไว้ทีหลัง") } },
    )
}

// ====================================================================== แกลเลอรี
@Composable
private fun GalleryScreen(model: VaultModel) {
    val items by produceState(emptyList<Item>(), model.version, model.folder) {
        value = withContext(Dispatchers.Default) { model.listing() }
    }
    val selected = remember { mutableStateListOf<String>() }
    LaunchedEffect(model.version, model.folder) { selected.retainAll(items.map { it.id }.toSet()) }
    var menu by remember { mutableStateOf(false) }
    var addMenu by remember { mutableStateOf(false) }
    var newFolder by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var info by remember { mutableStateOf<Item?>(null) }
    var exportId by remember { mutableStateOf<String?>(null) }

    val pickMedia = rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(200)) { uris ->
        model.suppressLock = false; model.importUris(uris)
    }
    val pickFiles = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        model.suppressLock = false; model.importUris(uris)
    }
    val saveFile = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { u ->
        model.suppressLock = false
        val id = exportId; exportId = null
        if (u != null && id != null) model.exportFile(id, u)
    }
    val saveKey = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { u ->
        model.suppressLock = false; u?.let { model.exportKeyfile(it) }
    }
    val saveBackup = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/zip")) { u ->
        model.suppressLock = false; u?.let { model.exportBackup(it) }
    }
    fun export(id: String) {
        exportId = id
        model.external { saveFile.launch(model.nameOf(id)) }
    }

    BackHandler(enabled = selected.isNotEmpty() || model.folder != null) {
        if (selected.isNotEmpty()) selected.clear() else model.up()
    }

    Scaffold(
        containerColor = Bg,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            if (selected.isNotEmpty()) {
                TopAppBar(
                    title = { Text("เลือก ${selected.size}") },
                    navigationIcon = { IconButton(onClick = { selected.clear() }) { Icon(Icons.Filled.Close, "ยกเลิก") } },
                    actions = {
                        if (selected.size == 1 && items.any { it.id == selected[0] && !it.folder })
                            IconButton(onClick = { export(selected[0]) }) { Icon(Icons.Filled.Download, "ส่งออก") }
                        IconButton(onClick = { confirmDelete = true }) { Icon(Icons.Filled.Delete, "ลบ") }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Color(0xFF2E3A5C)),
                    windowInsets = WindowInsets(0, 0, 0, 0),
                )
            } else {
                TopAppBar(
                    title = {
                        val crumbs = remember(model.version, model.folder) { model.breadcrumb() }
                        Text(crumbs.joinToString(" › ") { it.second }, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    },
                    navigationIcon = {
                        if (model.folder != null) IconButton(onClick = { model.up() }) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, "ขึ้น")
                        }
                    },
                    actions = {
                        IconButton(onClick = { newFolder = true }) { Icon(Icons.Filled.CreateNewFolder, "โฟลเดอร์ใหม่") }
                        IconButton(onClick = { model.lockNow("ล็อคแล้ว") }) { Icon(Icons.Filled.Lock, "ล็อค") }
                        Box {
                            IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, "เมนู") }
                            DropdownMenu(menu, { menu = false }) {
                                if (model.vault.needsKeyfile()) DropdownMenuItem(
                                    text = { Text("สำรองไฟล์กุญแจ") },
                                    onClick = { menu = false; model.external { saveKey.launch("bestspace.key") } })
                                DropdownMenuItem(
                                    text = { Text("สำรองตู้ทั้งหมด (.zip เข้ารหัส)") },
                                    onClick = {
                                        menu = false
                                        val d = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
                                        model.external { saveBackup.launch("bestspace-backup-$d.zip") }
                                    })
                            }
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Bg),
                    windowInsets = WindowInsets(0, 0, 0, 0),
                )
            }
        },
        floatingActionButton = {
            if (selected.isEmpty()) Box {
                FloatingActionButton(onClick = { addMenu = true }, containerColor = Accent) { Icon(Icons.Filled.Add, "เพิ่ม") }
                DropdownMenu(addMenu, { addMenu = false }) {
                    DropdownMenuItem(text = { Text("รูปภาพ / วิดีโอ") }, onClick = {
                        addMenu = false
                        model.external {
                            pickMedia.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo))
                        }
                    })
                    DropdownMenuItem(text = { Text("ไฟล์อื่นๆ") }, onClick = {
                        addMenu = false
                        model.external { pickFiles.launch(arrayOf("*/*")) }
                    })
                }
            }
        },
    ) { pad ->
        if (items.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(pad), contentAlignment = Alignment.Center) {
                Text("ยังไม่มีไฟล์\nกด + เพื่อเพิ่มรูป วิดีโอ หรือไฟล์", color = Color.Gray, textAlign = TextAlign.Center)
            }
        } else {
            LazyVerticalGrid(
                columns = GridCells.Adaptive(108.dp),
                modifier = Modifier.fillMaxSize().padding(pad).padding(horizontal = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                items(items, key = { it.id }) { item ->
                    val isSel = item.id in selected
                    TileView(
                        model, item, isSel,
                        onClick = {
                            when {
                                selected.isNotEmpty() -> if (isSel) selected.remove(item.id) else selected.add(item.id)
                                item.folder -> model.openFolder(item.id)
                                item.kind == Kind.IMAGE -> {
                                    val imgs = items.filter { !it.folder && it.kind == Kind.IMAGE }.map { it.id }
                                    model.screen = Screen.Viewer(imgs, imgs.indexOf(item.id).coerceAtLeast(0))
                                }
                                else -> info = item
                            }
                        },
                        onLongClick = { if (!isSel) selected.add(item.id) },
                    )
                }
            }
        }
    }

    if (newFolder) {
        var name by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { newFolder = false },
            title = { Text("โฟลเดอร์ใหม่") },
            text = { OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("ชื่อโฟลเดอร์") }) },
            confirmButton = {
                Button(onClick = { newFolder = false; model.newFolder(name) }, enabled = name.isNotBlank()) { Text("สร้าง") }
            },
            dismissButton = { TextButton(onClick = { newFolder = false }) { Text("ยกเลิก") } },
        )
    }
    if (confirmDelete) {
        val nDirs = items.count { it.folder && it.id in selected }
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("ลบ ${selected.size} รายการ?") },
            text = {
                Text("ไฟล์ที่เข้ารหัสจะถูกเขียนทับแล้วลบถาวร กู้คืนไม่ได้" +
                    if (nDirs > 0) "\nรวมทุกอย่างที่อยู่ในโฟลเดอร์ที่เลือกด้วย" else "")
            },
            confirmButton = {
                Button(onClick = {
                    confirmDelete = false
                    model.delete(selected.toList()); selected.clear()
                }) { Text("ลบ") }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("ยกเลิก") } },
        )
    }
    info?.let { it ->
        AlertDialog(
            onDismissRequest = { info = null },
            title = { Text(it.name, maxLines = 2, overflow = TextOverflow.Ellipsis) },
            text = {
                Text(
                    "ขนาด ${Media.fmtSize(it.size)}\n" +
                        (if (it.kind == Kind.VIDEO || it.kind == Kind.AUDIO) "\nการเล่นวิดีโอ/เสียงในแอปจะมาในเวอร์ชันถัดไป\n" else "") +
                        "\nส่งออก = ถอดรหัสเป็นไฟล์ปกตินอกตู้ (ไม่ปลอดภัยแล้ว)"
                )
            },
            confirmButton = { Button(onClick = { val id = it.id; info = null; export(id) }) { Text("ส่งออก") } },
            dismissButton = { TextButton(onClick = { info = null }) { Text("ปิด") } },
        )
    }
}

@Composable
private fun TileView(model: VaultModel, item: Item, selected: Boolean, onClick: () -> Unit, onLongClick: () -> Unit) {
    val thumb by produceState<Thumb?>(null, item.id) { value = model.thumb(item) }
    Box(
        Modifier.aspectRatio(1f).clip(RoundedCornerShape(6.dp)).background(Tile)
            .then(if (selected) Modifier.border(3.dp, Accent, RoundedCornerShape(6.dp)) else Modifier)
            .combinedClickable(onClick = onClick, onLongClick = onLongClick),
    ) {
        val t = thumb
        if (t != null) {
            Image(t.image, null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        } else {
            Column(Modifier.fillMaxSize().padding(6.dp), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center) {
                val icon = when {
                    item.folder -> Icons.Filled.Folder
                    item.kind == Kind.VIDEO -> Icons.Filled.PlayCircle
                    item.kind == Kind.AUDIO -> Icons.Filled.Audiotrack
                    else -> Icons.Filled.Description
                }
                Icon(icon, null, tint = if (item.folder) Color(0xFFFFC75F) else Color.LightGray, modifier = Modifier.size(40.dp))
                Spacer(Modifier.height(4.dp))
                Text(item.name, color = Color.White, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    textAlign = TextAlign.Center)
            }
        }
        if (item.kind == Kind.VIDEO && t != null) {
            Row(Modifier.align(Alignment.BottomEnd).padding(4.dp).background(Color(0xAA000000), RoundedCornerShape(4.dp))
                .padding(horizontal = 4.dp, vertical = 1.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Filled.PlayCircle, null, tint = Color.White, modifier = Modifier.size(12.dp))
                t.duration?.let { Text(" " + Media.fmtDuration(it), color = Color.White, fontSize = 11.sp) }
            }
        }
        if (selected) Icon(Icons.Filled.CheckCircle, null, tint = Accent,
            modifier = Modifier.align(Alignment.TopEnd).padding(4.dp).size(22.dp).background(Color.White, RoundedCornerShape(11.dp)))
    }
}

// ====================================================================== ดูรูป
@Composable
private fun ViewerScreen(model: VaultModel, s: Screen.Viewer) {
    val fids = s.fids
    if (fids.isEmpty()) { model.screen = Screen.Gallery; return }
    val pager = rememberPagerState(initialPage = s.start.coerceIn(0, fids.size - 1)) { fids.size }
    var chrome by remember { mutableStateOf(true) }
    var zoomed by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    val cur = fids[pager.currentPage.coerceIn(0, fids.size - 1)]
    var exportId by remember { mutableStateOf<String?>(null) }
    val saveFile = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { u ->
        model.suppressLock = false
        val id = exportId; exportId = null
        if (u != null && id != null) model.exportFile(id, u)
    }
    BackHandler { model.screen = Screen.Gallery }

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        HorizontalPager(state = pager, userScrollEnabled = !zoomed, key = { fids[it] }, modifier = Modifier.fillMaxSize()) { page ->
            ZoomImage(model, fids[page], onTap = { chrome = !chrome }, onZoom = { if (page == pager.currentPage) zoomed = it })
        }
        if (chrome) {
            Surface(color = Color(0xAA000000), modifier = Modifier.fillMaxWidth().align(Alignment.TopCenter)) {
                Row(Modifier.padding(4.dp), verticalAlignment = Alignment.CenterVertically) {
                    IconButton(onClick = { model.screen = Screen.Gallery }) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, "กลับ", tint = Color.White)
                    }
                    Column(Modifier.weight(1f)) {
                        Text(model.nameOf(cur), color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text("${pager.currentPage + 1} / ${fids.size}", color = Color.LightGray, fontSize = 12.sp)
                    }
                    IconButton(onClick = { exportId = cur; model.external { saveFile.launch(model.nameOf(cur)) } }) {
                        Icon(Icons.Filled.Download, "ส่งออก", tint = Color.White)
                    }
                    IconButton(onClick = { confirmDelete = true }) { Icon(Icons.Filled.Delete, "ลบ", tint = Color.White) }
                }
            }
        }
    }
    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("ลบรูปนี้?") },
            text = { Text("ไฟล์ที่เข้ารหัสจะถูกเขียนทับแล้วลบถาวร กู้คืนไม่ได้") },
            confirmButton = {
                Button(onClick = {
                    confirmDelete = false
                    val rest = fids - cur
                    model.delete(listOf(cur))
                    model.screen = if (rest.isEmpty()) Screen.Gallery
                    else Screen.Viewer(rest, pager.currentPage.coerceAtMost(rest.size - 1))
                }) { Text("ลบ") }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("ยกเลิก") } },
        )
    }
}

@Composable
private fun ZoomImage(model: VaultModel, fid: String, onTap: () -> Unit, onZoom: (Boolean) -> Unit) {
    var failed by remember(fid) { mutableStateOf(false) }
    val bmp by produceState<Bitmap?>(null, fid) {
        value = model.fullImage(fid, 2048)
        if (value == null) failed = true
    }
    DisposableEffect(fid) {
        onDispose { /* ปล่อยให้ GC เก็บ – ไม่ recycle ระหว่างที่อาจยังวาดอยู่ */ }
    }
    var scale by remember(fid) { mutableFloatStateOf(1f) }
    var offset by remember(fid) { mutableStateOf(Offset.Zero) }
    Box(
        Modifier.fillMaxSize()
            .pointerInput(fid) {
                detectTapGestures(
                    onTap = { onTap() },
                    onDoubleTap = { p ->
                        if (scale > 1f) { scale = 1f; offset = Offset.Zero; onZoom(false) }
                        else {
                            scale = 2.5f
                            offset = (Offset(size.width / 2f, size.height / 2f) - p) * 1.5f
                            onZoom(true)
                        }
                    },
                )
            }
            .pointerInput(fid) {
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false)
                    do {
                        val ev = awaitPointerEvent()
                        if (ev.changes.size > 1 || scale > 1f) {
                            val z = ev.calculateZoom()
                            val ns = (scale * z).coerceIn(1f, 8f)
                            scale = ns
                            offset = if (ns <= 1f) Offset.Zero else {
                                val o = offset + ev.calculatePan()
                                val mx = size.width * (ns - 1) / 2f; val my = size.height * (ns - 1) / 2f
                                Offset(o.x.coerceIn(-mx, mx), o.y.coerceIn(-my, my))
                            }
                            onZoom(ns > 1f)
                            ev.changes.forEach { if (it.positionChanged()) it.consume() }
                        }
                    } while (ev.changes.any { it.pressed })
                }
            },
        contentAlignment = Alignment.Center,
    ) {
        val b = bmp
        when {
            b != null -> Image(
                b.asImageBitmap(), null, contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize().graphicsLayer {
                    scaleX = scale; scaleY = scale; translationX = offset.x; translationY = offset.y
                },
            )
            failed -> Text("แสดงรูปนี้ไม่ได้ (ไฟล์ใหญ่เกินไปหรือรูปแบบไม่รองรับ)", color = Color.LightGray, textAlign = TextAlign.Center)
            else -> CircularProgressIndicator()
        }
    }
}
