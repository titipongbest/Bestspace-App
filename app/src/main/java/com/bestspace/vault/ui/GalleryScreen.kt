@file:OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)

package com.bestspace.vault.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Sort
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Archive
import androidx.compose.material.icons.filled.Audiotrack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.DriveFileMove
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Movie
import androidx.compose.material.icons.filled.PictureAsPdf
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.SelectAll
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.bestspace.vault.core.Mime
import com.bestspace.vault.core.Vault
import kotlinx.coroutines.delay

@Composable
fun GalleryScreen(model: VaultModel) {
    val l = model.listing
    val sel = model.selected
    val grid = rememberLazyGridState()
    var lastQuery by remember { mutableStateOf(model.query) }
    LaunchedEffect(model.query) {
        if (model.query == lastQuery) return@LaunchedEffect
        delay(250); lastQuery = model.query; model.refresh()
    }
    LaunchedEffect(model.folder, l.searching) { try { grid.scrollToItem(0) } catch (_: Exception) {} }
    BackHandler(enabled = model.busy == null && model.viewer == null && (sel.isNotEmpty() || model.folder != null || model.searchOpen)) {
        when {
            sel.isNotEmpty() -> sel.clear()
            model.searchOpen -> { model.searchOpen = false; model.query = ""; model.refresh() }
            else -> model.up()
        }
    }

    Scaffold(
        containerColor = Palette.Bg,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = { if (sel.isNotEmpty()) SelectionBar(model) else MainBar(model) },
        floatingActionButton = { if (sel.isEmpty()) AddFab(model) },
    ) { pad ->
        Column(Modifier.fillMaxSize().padding(pad)) {
            if (model.searchOpen) {
                IncognitoField(model.query, { model.query = it }, "ค้นหาชื่อไฟล์/โฟลเดอร์ทั้งตู้",
                    Modifier.fillMaxWidth().padding(horizontal = 12.dp), autoFocus = true)
            }
            if (l.searching) {
                Text("🔍 ผลการค้นหาทั้งตู้: “${model.query.trim()}”", color = Palette.Muted, fontSize = 13.sp,
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 4.dp))
            } else if (model.folder != null) {
                LazyRow(Modifier.fillMaxWidth(), contentPadding = PaddingValues(horizontal = 6.dp)) {
                    itemsIndexed(l.crumbs) { i, c ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            if (i > 0) Text("›", color = Palette.Muted)
                            TextButton(onClick = { model.openFolder(c.first) }) {
                                Text(if (c.first == null) "🏠 ${c.second}" else c.second,
                                    fontWeight = if (i == l.crumbs.size - 1) FontWeight.Bold else FontWeight.Normal,
                                    color = if (i == l.crumbs.size - 1) Palette.Fg else Palette.Accent, maxLines = 1)
                            }
                        }
                    }
                }
            }
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                for ((k, label) in VaultModel.KINDS) {
                    FilterChip(
                        selected = model.filter == k,
                        onClick = { model.filter = k; model.refresh() },
                        label = { Text("$label  ${l.counts[k] ?: 0}") },
                        colors = FilterChipDefaults.filterChipColors(selectedContainerColor = Palette.Accent,
                            selectedLabelColor = Color.White),
                    )
                }
            }
            Text("${l.files} ไฟล์ • ${l.dirs} โฟลเดอร์ • ${Mime.humanSize(l.bytes)}", color = Palette.Muted, fontSize = 12.sp,
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp))
            if (l.items.isEmpty()) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text(if (l.searching) "ไม่พบรายการที่ตรงกับคำค้นหา"
                    else "ยังไม่มีไฟล์ในที่นี่\nกด + เพื่อเพิ่มรูป วิดีโอ ไฟล์ หรือสร้างข้อความ/โฟลเดอร์",
                        color = Palette.Muted, textAlign = TextAlign.Center)
                }
            } else {
                LazyVerticalGrid(
                    columns = GridCells.Fixed(model.columns),
                    state = grid,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(start = 6.dp, end = 6.dp, top = 6.dp, bottom = 96.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    items(l.items, key = { it.id }) { item ->
                        val isSel = item.id in sel
                        Tile(model, item, isSel,
                            onClick = {
                                when {
                                    sel.isNotEmpty() -> if (isSel) sel.remove(item.id) else sel.add(item.id)
                                    item.isDir -> model.openFolder(item.id)
                                    else -> model.openViewer(item.id)
                                }
                            },
                            onLong = { if (!isSel) sel.add(item.id) })
                    }
                }
            }
        }
    }
}

@Composable
private fun MainBar(model: VaultModel) {
    var sortMenu by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    val l = model.listing
    TopAppBar(
        title = {
            Text(if (model.folder == null) "BestSpace" else l.crumbs.last().second, maxLines = 1, overflow = TextOverflow.Ellipsis)
        },
        navigationIcon = {
            if (model.folder != null) IconButton(onClick = { model.up() }) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "ขึ้น") }
        },
        actions = {
            IconButton(onClick = {
                model.searchOpen = !model.searchOpen
                if (!model.searchOpen && model.query.isNotEmpty()) { model.query = ""; model.refresh() }
            }) { Icon(Icons.Filled.Search, "ค้นหา") }
            Box {
                IconButton(onClick = { sortMenu = true }) { Icon(Icons.AutoMirrored.Filled.Sort, "เรียง") }
                DropdownMenu(sortMenu, { sortMenu = false }) {
                    VaultModel.SORTS.forEachIndexed { i, s ->
                        DropdownMenuItem(text = { Text((if (i == model.sort) "✓  " else "     ") + s) },
                            onClick = { sortMenu = false; model.setSortMode(i) })
                    }
                }
            }
            IconButton(onClick = { model.requestLock("ล็อคแล้ว") }) { Icon(Icons.Filled.Lock, "ล็อค") }
            Box {
                IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, "เมนู") }
                DropdownMenu(menu, { menu = false }) {
                    MenuItem("⇣ นำเข้าไฟล์ .bsx…") { menu = false; model.importBsx() }
                    Row(Modifier.padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("ขนาดภาพย่อ", Modifier.weight(1f))
                        TextButton(onClick = { model.setCols(model.columns + 1) }, enabled = model.columns < 6) { Text("−") }
                        Text("${model.columns}")
                        TextButton(onClick = { model.setCols(model.columns - 1) }, enabled = model.columns > 2) { Text("+") }
                    }
                    HorizontalDivider()
                    MenuItem("💾 สำรองทั้งตู้ (ยังเข้ารหัส) ไปยังโฟลเดอร์…") { menu = false; model.backupVault() }
                    MenuItem("🔑 เปลี่ยนรหัสผ่านหลัก…") { menu = false; model.changePassword() }
                    if (model.vault.needsKeyfile()) MenuItem("🔑 สำรองไฟล์กุญแจ…") { menu = false; model.backupKeyfile() }
                    else MenuItem("🔑 เพิ่มไฟล์กุญแจให้ตู้นี้ (กันเดารหัสออฟไลน์)…") { menu = false; model.addKeyfile() }
                    MenuItem("🧹 ล้างแคชและร่องรอย…") { menu = false; model.clearCache() }
                    MenuItem("📂 เลือกตู้อื่น…") { menu = false; model.browseVault() }
                    HorizontalDivider()
                    MenuItem("🛡 ความปลอดภัย / เกี่ยวกับ") { menu = false; model.securityInfo() }
                }
            }
        },
        colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Bg),
        windowInsets = WindowInsets(0, 0, 0, 0),
    )
}

@Composable
fun MenuItem(text: String, onClick: () -> Unit) {
    DropdownMenuItem(text = { Text(text) }, onClick = onClick)
}

@Composable
private fun SelectionBar(model: VaultModel) {
    val sel = model.selected
    var menu by remember { mutableStateOf(false) }
    TopAppBar(
        title = { Text("เลือก ${sel.size}") },
        navigationIcon = { IconButton(onClick = { sel.clear() }) { Icon(Icons.Filled.Close, "ยกเลิก") } },
        actions = {
            IconButton(onClick = { sel.clear(); sel.addAll(model.listing.items.map { it.id }) }) { Icon(Icons.Filled.SelectAll, "เลือกทั้งหมด") }
            IconButton(onClick = { model.move(sel.toList()) }) { Icon(Icons.Filled.DriveFileMove, "ย้าย") }
            IconButton(onClick = { model.shareItems(sel.toList()) }) { Icon(Icons.Filled.Share, "แชร์ .bsx") }
            IconButton(onClick = { model.delete(sel.toList()) }) { Icon(Icons.Filled.Delete, "ลบ", tint = Palette.Danger) }
            Box {
                IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, "เมนู") }
                DropdownMenu(menu, { menu = false }) {
                    val one = sel.singleOrNull()
                    DropdownMenuItem(text = { Text("⇡ ส่งออก (ถอดรหัส)…") }, onClick = { menu = false; model.exportItems(sel.toList()) })
                    DropdownMenuItem(text = { Text("☁ แชร์แบบเข้ารหัส (.bsx)…") }, onClick = { menu = false; model.shareItems(sel.toList()) })
                    DropdownMenuItem(text = { Text("📁 ย้ายไปโฟลเดอร์…") }, onClick = { menu = false; model.move(sel.toList()) })
                    if (one != null) DropdownMenuItem(text = { Text("✏ เปลี่ยนชื่อ…") }, onClick = { menu = false; model.rename(one) })
                    if (one != null && !Vault.isDir(one)) {
                        DropdownMenuItem(text = { Text("↗ เปิดด้วยแอปอื่น (ชั่วคราว)…") }, onClick = { menu = false; model.openExternal(one) })
                        DropdownMenuItem(text = { Text("ℹ ข้อมูลไฟล์") }, onClick = { menu = false; model.fileInfo(one) })
                    }
                }
            }
        },
        colors = TopAppBarDefaults.topAppBarColors(containerColor = Color(0xFF2E3A5C)),
        windowInsets = WindowInsets(0, 0, 0, 0),
    )
}

@Composable
private fun AddFab(model: VaultModel) {
    var open by remember { mutableStateOf(false) }
    Box {
        FloatingActionButton(onClick = { open = true }, containerColor = Palette.Accent, contentColor = Color.White) {
            Icon(Icons.Filled.Add, "เพิ่ม")
        }
        DropdownMenu(open, { open = false }) {
            DropdownMenuItem(text = { Text("🖼 รูปภาพ / วิดีโอ") }, onClick = { open = false; model.addMedia() })
            DropdownMenuItem(text = { Text("📄 ไฟล์ใดๆ") }, onClick = { open = false; model.addFiles() })
            DropdownMenuItem(text = { Text("📂 นำเข้าทั้งโฟลเดอร์") }, onClick = { open = false; model.addFolder() })
            HorizontalDivider()
            DropdownMenuItem(text = { Text("📝 ข้อความใหม่") }, onClick = { open = false; model.newText() })
            DropdownMenuItem(text = { Text("＋ โฟลเดอร์ใหม่") }, onClick = { open = false; model.newFolder() })
            DropdownMenuItem(text = { Text("⇣ นำเข้า .bsx") }, onClick = { open = false; model.importBsx() })
        }
    }
}

fun iconFor(item: Item): ImageVector = when {
    item.isDir -> Icons.Filled.Folder
    item.kind == "image" -> Icons.Filled.Image
    item.kind == "video" -> Icons.Filled.Movie
    item.audio -> Icons.Filled.Audiotrack
    Mime.ext(item.name) == "pdf" -> Icons.Filled.PictureAsPdf
    Mime.ext(item.name) in Mime.ARCHIVE_EXT -> Icons.Filled.Archive
    else -> Icons.Filled.Description
}

@Composable
private fun Tile(model: VaultModel, item: Item, selected: Boolean, onClick: () -> Unit, onLong: () -> Unit) {
    val thumbId = if (item.isDir) item.cover else if (item.media) item.id else null
    val thumb by produceState(initialValue = thumbId?.let { model.thumbCached(it) }, thumbId, model.thumbEpoch) {
        value = thumbId?.let { model.thumb(it) }
    }
    Column(Modifier.combinedClickable(onClick = onClick, onLongClick = onLong)) {
        Box(
            Modifier.fillMaxWidth().aspectRatio(1f).clip(RoundedCornerShape(8.dp)).background(Palette.Panel2)
                .then(if (selected) Modifier.border(3.dp, Palette.Accent, RoundedCornerShape(8.dp)) else Modifier),
        ) {
            val t = thumb
            if (t != null) Image(t.image, null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            if (item.isDir) {
                if (t != null) Box(Modifier.fillMaxSize().background(Color(0x66000000)))
                Icon(Icons.Filled.Folder, null, tint = Palette.Folder, modifier = Modifier.align(Alignment.Center).size(44.dp))
                Text("${item.count}", color = Color.White, fontSize = 11.sp,
                    modifier = Modifier.align(Alignment.BottomEnd).padding(5.dp)
                        .background(Color(0xAA000000), RoundedCornerShape(4.dp)).padding(horizontal = 5.dp, vertical = 1.dp))
            } else if (t == null) {
                Column(Modifier.align(Alignment.Center), horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(iconFor(item), null, tint = Palette.Muted, modifier = Modifier.size(36.dp))
                    val ext = Mime.ext(item.name).uppercase().take(5)
                    if (ext.isNotEmpty()) Text(ext, color = Palette.Muted, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                }
            }
            if (item.kind == "video" && t != null) {
                Row(Modifier.align(Alignment.BottomEnd).padding(5.dp).background(Color(0xAA000000), RoundedCornerShape(4.dp))
                    .padding(horizontal = 4.dp, vertical = 1.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Filled.PlayArrow, null, tint = Color.White, modifier = Modifier.size(12.dp))
                    t.duration?.let { Text(Media.fmtDuration(it), color = Color.White, fontSize = 11.sp) }
                }
            }
            if (selected) Icon(Icons.Filled.CheckCircle, null, tint = Palette.Accent,
                modifier = Modifier.align(Alignment.TopEnd).padding(4.dp).size(22.dp).background(Color.White, CircleShape))
        }
        Spacer(Modifier.height(3.dp))
        Text(item.name, color = Palette.Fg, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth().padding(horizontal = 2.dp))
    }
}
