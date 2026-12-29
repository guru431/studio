package studio.agent.android

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.*

internal enum class Section(val glyph: Glyph, private val ru: String, private val en: String) {
    Status(Glyph.Plug, "Статус", "Status"),
    Agents(Glyph.Code, "Агенты", "Agents"),
    Activity(Glyph.Activity, "Активность", "Activity"),
    Settings(Glyph.Settings, "Настройки", "Settings"),
    Android(Glyph.Phone, "Android", "Android");

    val title get() = tr(ru, en)
}

@Composable
internal fun Header(back: (() -> Unit)? = null, trailing: @Composable () -> Unit) {
    val density = LocalDensity.current
    val keyboard = WindowInsets.ime.getBottom(density)
    if (keyboard > 0 && LocalWindowInfo.current.containerSize.height - keyboard < with(density) { 240.dp.roundToPx() }) return
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
        if (back == null) AgentMark(34.dp)
        else IconButton(onClick = back, modifier = Modifier.semantics { contentDescription = tr("Назад", "Back") }) {
            Symbol(Glyph.Back)
        }
        Text("Studio Agent", Modifier.weight(1f), fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
        trailing()
    }
    HorizontalDivider()
}

@Composable
internal fun Banner(text: String, dismiss: () -> Unit) {
    if (text.isBlank()) return
    val colors = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().background(colors.secondaryContainer).padding(start = 16.dp, end = 4.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Symbol(Glyph.Info, colors.secondary, 20.dp)
        Text(text, Modifier.weight(1f).heightIn(max = 96.dp).verticalScroll(rememberScrollState())
            .padding(vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
            style = MaterialTheme.typography.bodyMedium)
        IconButton(onClick = dismiss, Modifier.semantics { contentDescription = tr("Закрыть", "Close") }) {
            Symbol(Glyph.Close, size = 20.dp)
        }
    }
}

@Composable
internal fun ColumnScope.Page(centered: Boolean = false, scroll: ScrollState = rememberScrollState(),
                              content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(scroll).padding(12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = if (centered) Arrangement.Center else Arrangement.Top) {
        Column(Modifier.widthIn(max = if (centered) 440.dp else 560.dp).fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(10.dp), content = content)
    }
}

@Composable
internal fun ColumnScope.Dashboard(online: Boolean, running: Boolean, busy: Boolean, notice: String, dismiss: () -> Unit,
                                   request: Any?, content: @Composable ColumnScope.(Section, (Section) -> Unit) -> Unit) {
    var section by rememberSaveable { mutableStateOf(Section.Status) }
    val scroll = rememberScrollState()
    val focus = LocalFocusManager.current
    val colors = MaterialTheme.colorScheme
    fun open(target: Section) {
        focus.clearFocus()
        section = target
    }
    BackHandler(section != Section.Status) { open(Section.Status) }
    LaunchedEffect(section) { scroll.scrollTo(0) }
    LaunchedEffect(request) {
        if (request != null) {
            open(Section.Activity)
            scroll.scrollTo(0)
        }
    }
    Header {
        val color = if (online) colors.tertiary else if (running) colors.secondary else colors.onSurfaceVariant
        Row(Modifier.background(color.copy(alpha = .10f), CircleShape).padding(horizontal = 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Box(Modifier.size(7.dp).background(color, CircleShape))
            Text(when {
                online -> tr("На связи", "Online")
                running -> tr("Нет связи", "Offline")
                else -> tr("Отключено", "Disconnected")
            }, color = color, style = MaterialTheme.typography.labelMedium)
        }
    }
    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    Banner(notice, dismiss)
    Page(scroll = scroll) { content(section, ::open) }
    if (WindowInsets.ime.getBottom(LocalDensity.current) == 0) Surface {
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
            HorizontalDivider()
            Row(Modifier.widthIn(max = 600.dp).fillMaxWidth().selectableGroup(), verticalAlignment = Alignment.Top) {
                for (target in Section.entries) {
                    val selected = section == target
                    val tint = if (selected) colors.secondary else colors.onSurfaceVariant
                    val wide = target == Section.Activity || target == Section.Settings
                    Column(Modifier.weight(if (wide) 1.35f else 1f).selectable(selected, role = Role.Tab) { open(target) }
                        .padding(bottom = 8.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Spacer(Modifier.width(38.dp).height(3.dp).background(
                            if (selected) tint else Color.Transparent, CircleShape))
                        Spacer(Modifier.height(8.dp))
                        Symbol(target.glyph, tint)
                        Spacer(Modifier.height(3.dp))
                        Text(target.title, color = tint, textAlign = TextAlign.Center,
                            fontSize = 11.sp, lineHeight = 14.sp, fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium)
                    }
                }
            }
        }
    }
}
