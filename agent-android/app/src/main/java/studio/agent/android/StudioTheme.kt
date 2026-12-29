package studio.agent.android

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.*
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.*

// «Бумага» и «Графит» настольного Studio Agent.
@Composable
internal fun StudioTheme(theme: String = "system", content: @Composable () -> Unit) {
    val dark = theme == "dark" || theme == "system" && isSystemInDarkTheme()
    val colors = if (dark) darkColorScheme(
        primary = Color(0xFFECECEC), onPrimary = Color(0xFF111111),
        secondary = Color(0xFFECECEC), secondaryContainer = Color(0xFF383838),
        tertiary = Color(0xFF3ECF8E), error = Color(0xFFF87171), onError = Color(0xFF111111),
        surface = Color(0xFF262626), surfaceVariant = Color(0xFF303030),
        onSurface = Color(0xFFECECEC), onSurfaceVariant = Color(0xFFA3A3A3),
        outline = Color(0xFF858585), outlineVariant = Color(0xFF3D3D3D)
    ) else lightColorScheme(
        primary = Color(0xFFC96442), onPrimary = Color.White,
        secondary = Color(0xFFA34505), secondaryContainer = Color(0xFFFFF0E4),
        tertiary = Color(0xFF237348), error = Color(0xFFB42318), onError = Color.White,
        surface = Color.White, surfaceVariant = Color(0xFFEFEBE4),
        onSurface = Color(0xFF1F1D1A), onSurfaceVariant = Color(0xFF625D54),
        outline = Color(0xFF7F786C), outlineVariant = Color(0xFFE3DFD6)
    )
    MaterialTheme(colorScheme = colors, shapes = Shapes(
        small = RoundedCornerShape(9.dp), medium = RoundedCornerShape(12.dp),
        large = RoundedCornerShape(16.dp), extraLarge = RoundedCornerShape(16.dp)
    )) {
        Surface(Modifier.fillMaxSize(), color = if (dark) Color(0xFF1B1B1B) else Color(0xFFFBFAF7),
            contentColor = colors.onSurface, content = content)
    }
}

@Composable
internal fun AgentMark(size: Dp) {
    Box(Modifier.size(size).clip(RoundedCornerShape(22)), contentAlignment = Alignment.Center) {
        Image(painterResource(R.drawable.agent_gradient), null, Modifier.fillMaxSize())
        Image(painterResource(R.drawable.ic_agent), null, Modifier.fillMaxSize(.75f))
    }
}

// Линейные значки 24×24, как в app/static/js/icons.js.
internal enum class Glyph(data: String) {
    Plug("M9 3v5m6-5v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"),
    Activity("M2 12h5l3-9 4 18 3-9h5"),
    Settings("M4 6h5m4 0h7M4 12h10m4 0h2M4 18h3m4 0h9M9 4h4v4H9zM14 10h4v4h-4zM7 16h4v4H7z"),
    Shield("M12 22s7-3.5 7-10V6l-7-3-7 3v6c0 6.5 7 10 7 10Z M9 12l2 2 4-4"),
    Folder("M3 6.5h6l2 2h10V19H3z"),
    Person("M8 8a4 4 0 1 1 8 0a4 4 0 1 1-8 0M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2"),
    Phone("M8 3h8a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM11 18h2"),
    Globe("M3 12a9 9 0 1 1 18 0a9 9 0 1 1-18 0M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"),
    Lock("M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3"),
    Code("M4 6l5 5-5 5M11 18h9"),
    Power("M12 3v9M6.3 7a8 8 0 1 0 11.4 0"),
    Stop("M7 6h10q1 0 1 1v10q0 1-1 1H7q-1 0-1-1V7q0-1 1-1z"),
    Play("M8 5.5v13l10.5-6.5z"),
    Pause("M9 6v12M15 6v12"),
    Back("M20 12H4m7-7-7 7 7 7"),
    Next("M9 6l6 6-6 6"),
    Arrow("M4 12h16m-7-7 7 7-7 7"),
    Check("M6 12.5l4 4 8-9"),
    Close("M6 6l12 12M18 6L6 18"),
    Info("M3 12a9 9 0 1 1 18 0a9 9 0 1 1-18 0M12 11v6M12 7.5v.5"),
    Apps("M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z"),
    Draft("M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"),
    Doc("M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5"),
    Photo("M6 4h12q3 0 3 3v10q0 3-3 3H6q-3 0-3-3V7q0-3 3-3zM7 10a2 2 0 1 1 4 0a2 2 0 1 1-4 0M21 16l-5-5-9 9"),
    Plus("M12 5v14M5 12h14"),
    Search("M4.5 11a6.5 6.5 0 1 1 13 0a6.5 6.5 0 1 1-13 0M16 16l4.5 4.5"),
    Trash("M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6m4-6v6");

    val path = PathParser().parsePathString(data).toPath()
}

@Composable
internal fun Symbol(glyph: Glyph, tint: Color = LocalContentColor.current, size: Dp = 22.dp) {
    Canvas(Modifier.size(size)) {
        scale(this.size.width / 24f, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(glyph.path, tint, style = Stroke(1.8f, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

@Composable
internal fun Panel(content: @Composable ColumnScope.() -> Unit) {
    Surface(Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp), content = content)
    }
}

@Composable
internal fun Heading(title: String, large: Boolean = false) {
    Text(title, Modifier.semantics { heading() }, fontWeight = FontWeight.SemiBold,
        style = if (large) MaterialTheme.typography.headlineSmall else MaterialTheme.typography.titleMedium)
}

@Composable
internal fun Hint(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
internal fun Entry(title: String, text: String, glyph: Glyph, type: KeyboardType = KeyboardType.Text,
                   done: Boolean = false, change: (String) -> Unit) {
    val secret = type == KeyboardType.Password || type == KeyboardType.NumberPassword
    val colors = MaterialTheme.colorScheme
    OutlinedTextField(text, change, singleLine = true, label = { Text(title) }, modifier = Modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.small, leadingIcon = { Symbol(glyph, size = 20.dp) },
        colors = OutlinedTextFieldDefaults.colors(focusedContainerColor = colors.surface,
            unfocusedContainerColor = colors.surface, focusedBorderColor = colors.secondary,
            focusedLabelColor = colors.secondary, focusedLeadingIconColor = colors.secondary),
        visualTransformation = if (secret) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = type, imeAction = if (done) ImeAction.Done else ImeAction.Next))
}

internal enum class Style { Primary, Outline, Stop, Danger }

@Composable
internal fun Action(label: String, glyph: Glyph, modifier: Modifier = Modifier, enabled: Boolean = true,
                    style: Style = Style.Primary, click: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    val danger = style == Style.Stop || style == Style.Danger
    val filled = style == Style.Primary || style == Style.Stop
    val tint = when {
        danger && filled -> colors.onError
        danger -> colors.error
        filled -> colors.onPrimary
        else -> colors.secondary
    }
    Button(onClick = click, enabled = enabled, shape = MaterialTheme.shapes.small,
        modifier = modifier.fillMaxWidth().heightIn(min = 48.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = if (!filled) Color.Transparent else if (danger) colors.error else colors.primary,
            contentColor = tint, disabledContainerColor = if (filled) colors.surfaceVariant else Color.Transparent,
            disabledContentColor = colors.onSurfaceVariant),
        border = if (style == Style.Outline) BorderStroke(1.dp, colors.outlineVariant) else null,
        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp)) {
        Symbol(glyph, size = 20.dp)
        Spacer(Modifier.width(8.dp))
        Text(label, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.Center)
    }
}

@Composable
internal fun Option(title: String, checked: Boolean, enabled: Boolean, glyph: Glyph? = null,
                    detail: String? = null, change: (Boolean) -> Unit) {
    val colors = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clip(MaterialTheme.shapes.small)
        .toggleable(checked, enabled = enabled, role = Role.Switch, onValueChange = change)
        .padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        if (glyph != null) Symbol(glyph, if (checked) colors.secondary else colors.onSurfaceVariant)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, fontSize = 15.sp, fontWeight = FontWeight.Medium)
            if (detail != null) Hint(detail)
        }
        Switch(checked, onCheckedChange = null, enabled = enabled,
            colors = SwitchDefaults.colors(uncheckedTrackColor = colors.surfaceVariant,
                checkedThumbColor = colors.onPrimary))
    }
}
