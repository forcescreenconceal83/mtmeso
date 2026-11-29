package com.cortexia.monitor.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextMeasurer
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cortexia.monitor.ui.theme.CortexColors
import java.util.Locale
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

internal fun Double.safeRoundToInt(fallback: Int = 0): Int =
    if (isFinite()) roundToInt() else fallback

internal fun Float.safeRoundToInt(fallback: Int = 0): Int =
    if (isFinite()) roundToInt() else fallback

internal fun Double.finiteOrZero(): Double =
    if (isFinite()) this else 0.0

private val AXIS_STYLE = TextStyle(color = CortexColors.TextMuted, fontSize = 10.sp)
private val TIP_STYLE = TextStyle(color = CortexColors.TextPrimary, fontSize = 11.sp)

private class Pads {
    var left = 120f
    var top = 90f
    var bottom = 60f
}

private fun DrawScope.computePads(p: Pads, tm: TextMeasurer, minV: Double, maxV: Double, yFmt: (Double) -> String) {
    p.top = 30.dp.toPx()
    p.bottom = 22.dp.toPx()
    p.left = (0..4).maxOf {
        val sample = (minV + (maxV - minV) * it / 4.0).finiteOrZero()
        tm.measure(yFmt(sample), AXIS_STYLE).size.width
    }.toFloat() + 10.dp.toPx()
}

private fun DrawScope.drawGrid(p: Pads, tm: TextMeasurer, minV: Double, maxV: Double, yFmt: (Double) -> String) {
    val chartH = (size.height - p.bottom - p.top).coerceAtLeast(1f)
    for (i in 0..4) {
        val frac = i / 4f
        val y = p.top + chartH * (1 - frac)
        drawLine(
            CortexColors.Outline, Offset(p.left, y), Offset(size.width.coerceAtLeast(p.left), y), 1f,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 6f)),
        )
        val sample = (minV + (maxV - minV) * frac).finiteOrZero()
        val layout = tm.measure(yFmt(sample), AXIS_STYLE)
        drawText(layout, topLeft = Offset((p.left - layout.size.width - 6.dp.toPx()).coerceAtLeast(0f), y - layout.size.height / 2f))
    }
}

private fun DrawScope.drawXLabels(p: Pads, tm: TextMeasurer, labels: List<String>, xOf: (Int) -> Float) {
    if (labels.isEmpty()) return
    val count = minOf(5, labels.size)
    val step = max(1, (labels.size - 1) / max(1, count - 1))
    var i = 0
    while (i < labels.size) {
        val layout = tm.measure(labels[i], AXIS_STYLE)
        val x = (xOf(i) - layout.size.width / 2f).coerceIn(p.left, (size.width - layout.size.width).coerceAtLeast(p.left))
        drawText(layout, topLeft = Offset(x, size.height - p.bottom + 4.dp.toPx()))
        i += step
    }
}

private fun DrawScope.drawTooltip(p: Pads, tm: TextMeasurer, text: String, x: Float) {
    val layout = tm.measure(text, TIP_STYLE)
    val padH = 8.dp.toPx()
    val w = layout.size.width + padH * 2
    val h = layout.size.height + 6.dp.toPx()
    val maxLeft = (size.width - w).coerceAtLeast(0f)
    val safeX = if (x.isFinite()) x else p.left
    val left = (safeX - w / 2f).coerceIn(p.left.coerceAtMost(maxLeft), maxLeft)
    drawRoundRect(CortexColors.SurfaceHigh, Offset(left, 0f), Size(w, h), CornerRadius(10f))
    drawRoundRect(CortexColors.Outline, Offset(left, 0f), Size(w, h), CornerRadius(10f), style = Stroke(1f))
    drawText(layout, topLeft = Offset(left + padH, 3.dp.toPx()))
}

private fun Modifier.selectable(key: Any, xToIndex: (Float) -> Int, onSelect: (Int?) -> Unit): Modifier =
    this
        .pointerInput(key) { detectTapGestures { o -> onSelect(xToIndex(o.x)) } }
        .pointerInput(key) {
            detectHorizontalDragGestures { change, _ -> onSelect(xToIndex(change.position.x)) }
        }

@Composable
fun LineChart(
    values: List<Double>,
    labels: List<String>,
    modifier: Modifier = Modifier,
    color: Color = CortexColors.Primary,
    height: Dp = 220.dp,
    yFormatter: (Double) -> String = { it.safeRoundToInt().toString() },
    tooltip: (Int) -> String = { "${labels.getOrElse(it) { "" }}: ${yFormatter(values.getOrElse(it) { 0.0 })}" },
    zeroLine: Boolean = false,
) {
    val cleanValues = remember(values) { values.map { it.finiteOrZero() } }
    if (cleanValues.isEmpty()) {
        EmptyChart(modifier, height); return
    }
    val tm = rememberTextMeasurer()
    val pads = remember { Pads() }
    val widthHolder = remember { floatArrayOf(1f) }
    var selected by remember(cleanValues) { mutableStateOf<Int?>(null) }
    val xToIndex = { x: Float ->
        val usable = (widthHolder[0] - pads.left).coerceAtLeast(1f)
        if (cleanValues.size <= 1) 0
        else (((x - pads.left) / usable) * (cleanValues.size - 1)).safeRoundToInt().coerceIn(0, cleanValues.lastIndex)
    }
    Canvas(
        modifier
            .fillMaxWidth()
            .height(height)
            .selectable(cleanValues, xToIndex) { selected = it }
    ) {
        widthHolder[0] = size.width
        var minV = cleanValues.min()
        var maxV = cleanValues.max()
        if (zeroLine) { minV = minOf(minV, 0.0); maxV = maxOf(maxV, 0.0) }
        if (maxV - minV < 1e-9) { maxV += 1.0; minV -= 1.0 }
        val pad = (maxV - minV) * 0.08
        minV -= pad; maxV += pad
        computePads(pads, tm, minV, maxV, yFormatter)
        val chartH = (size.height - pads.bottom - pads.top).coerceAtLeast(1f)
        val usable = (size.width - pads.left).coerceAtLeast(1f)
        val xOf = { i: Int ->
            if (cleanValues.size == 1) pads.left + usable / 2f else pads.left + usable * i / (cleanValues.size - 1)
        }
        val denom = (maxV - minV).takeIf { it > 1e-12 } ?: 1.0
        val yOf = { v: Double -> (pads.top + chartH * (1 - (v.finiteOrZero() - minV) / denom)).toFloat() }

        drawGrid(pads, tm, minV, maxV, yFormatter)
        if (zeroLine && minV < 0 && maxV > 0) {
            drawLine(CortexColors.TextMuted, Offset(pads.left, yOf(0.0)), Offset(size.width, yOf(0.0)), 1.5f)
        }
        val line = Path()
        cleanValues.forEachIndexed { i, v -> if (i == 0) line.moveTo(xOf(i), yOf(v)) else line.lineTo(xOf(i), yOf(v)) }
        val area = Path().apply {
            addPath(line)
            lineTo(xOf(cleanValues.lastIndex), pads.top + chartH)
            lineTo(xOf(0), pads.top + chartH)
            close()
        }
        drawPath(area, Brush.verticalGradient(listOf(color.copy(alpha = 0.35f), Color.Transparent), pads.top, pads.top + chartH))
        drawPath(line, color, style = Stroke(width = 2.dp.toPx(), cap = StrokeCap.Round))
        if (cleanValues.size <= 40) cleanValues.forEachIndexed { i, v -> drawCircle(color, 2.dp.toPx(), Offset(xOf(i), yOf(v))) }
        drawXLabels(pads, tm, labels, xOf)

        selected?.takeIf { it in cleanValues.indices }?.let { i ->
            val x = xOf(i)
            drawLine(CortexColors.TextMuted, Offset(x, pads.top), Offset(x, pads.top + chartH), 1.5f)
            drawCircle(Color.White, 5.dp.toPx(), Offset(x, yOf(cleanValues[i])))
            drawCircle(color, 3.dp.toPx(), Offset(x, yOf(cleanValues[i])))
            drawTooltip(pads, tm, tooltip(i), x)
        }
    }
}

@Composable
fun BarChart(
    values: List<Double>,
    labels: List<String>,
    modifier: Modifier = Modifier,
    height: Dp = 200.dp,
    positive: Color = CortexColors.Positive,
    negative: Color = CortexColors.Negative,
    yFormatter: (Double) -> String = { String.format(Locale.US, "%.1f", it.finiteOrZero()) },
    tooltip: (Int) -> String = { "${labels.getOrElse(it) { "" }}: ${yFormatter(values.getOrElse(it) { 0.0 })}" },
) {
    val cleanValues = remember(values) { values.map { it.finiteOrZero() } }
    if (cleanValues.isEmpty()) {
        EmptyChart(modifier, height); return
    }
    val tm = rememberTextMeasurer()
    val pads = remember { Pads() }
    val widthHolder = remember { floatArrayOf(1f) }
    var selected by remember(cleanValues) { mutableStateOf<Int?>(null) }
    val xToIndex = { x: Float ->
        val slot = ((widthHolder[0] - pads.left) / cleanValues.size).coerceAtLeast(1e-3f)
        val rawIdx = (x - pads.left) / slot
        (if (rawIdx.isFinite()) rawIdx.toInt() else 0).coerceIn(0, cleanValues.lastIndex)
    }
    Canvas(
        modifier
            .fillMaxWidth()
            .height(height)
            .selectable(cleanValues, xToIndex) { selected = it }
    ) {
        widthHolder[0] = size.width
        var minV = minOf(cleanValues.min(), 0.0)
        var maxV = maxOf(cleanValues.max(), 0.0)
        if (maxV - minV < 1e-9) maxV += 1.0
        val pad = (maxV - minV) * 0.08
        if (minV < 0) minV -= pad
        maxV += pad
        computePads(pads, tm, minV, maxV, yFormatter)
        val chartH = (size.height - pads.bottom - pads.top).coerceAtLeast(1f)
        val slot = ((size.width - pads.left) / cleanValues.size).coerceAtLeast(1f)
        val barW = (slot * 0.7f).coerceAtLeast(2f)
        val denom = (maxV - minV).takeIf { it > 1e-12 } ?: 1.0
        val yOf = { v: Double -> (pads.top + chartH * (1 - (v.finiteOrZero() - minV) / denom)).toFloat() }
        drawGrid(pads, tm, minV, maxV, yFormatter)
        val zeroY = yOf(0.0)
        drawLine(CortexColors.TextMuted, Offset(pads.left, zeroY), Offset(size.width, zeroY), 1.5f)
        cleanValues.forEachIndexed { i, v ->
            val left = pads.left + slot * i + (slot - barW) / 2
            val top = minOf(yOf(v), zeroY)
            val h = abs(yOf(v) - zeroY).coerceAtLeast(1f)
            val c = if (v >= 0) positive else negative
            drawRoundRect(
                if (selected == null || selected == i) c else c.copy(alpha = 0.45f),
                Offset(left, top), Size(barW, h), CornerRadius(3f),
            )
        }
        drawXLabels(pads, tm, labels) { i -> pads.left + slot * i + slot / 2 }
        selected?.takeIf { it in cleanValues.indices }?.let { i ->
            drawTooltip(pads, tm, tooltip(i), pads.left + slot * i + slot / 2)
        }
    }
}

@Composable
fun GroupedBarChart(
    a: List<Double>,
    b: List<Double>,
    labels: List<String>,
    modifier: Modifier = Modifier,
    colorA: Color = CortexColors.Positive,
    colorB: Color = CortexColors.Negative,
    nameA: String = "A",
    nameB: String = "B",
    height: Dp = 200.dp,
) {
    val count = maxOf(a.size, b.size)
    if (count == 0) {
        EmptyChart(modifier, height); return
    }
    val cleanA = remember(a, count) { List(count) { i -> a.getOrElse(i) { 0.0 }.finiteOrZero().coerceAtLeast(0.0) } }
    val cleanB = remember(b, count) { List(count) { i -> b.getOrElse(i) { 0.0 }.finiteOrZero().coerceAtLeast(0.0) } }
    val tm = rememberTextMeasurer()
    val pads = remember { Pads() }
    val widthHolder = remember { floatArrayOf(1f) }
    var selected by remember(cleanA, cleanB) { mutableStateOf<Int?>(null) }
    val xToIndex = { x: Float ->
        val slot = ((widthHolder[0] - pads.left) / count).coerceAtLeast(1e-3f)
        val rawIdx = (x - pads.left) / slot
        (if (rawIdx.isFinite()) rawIdx.toInt() else 0).coerceIn(0, count - 1)
    }
    val fmt = { v: Double -> v.safeRoundToInt().toString() }
    Column(modifier) {
        Canvas(
            Modifier
                .fillMaxWidth()
                .height(height)
                .selectable(cleanA to cleanB, xToIndex) { selected = it }
        ) {
            widthHolder[0] = size.width
            val peakVal = maxOf(cleanA.maxOrNull() ?: 0.0, cleanB.maxOrNull() ?: 0.0)
            val maxV = maxOf(1.0, peakVal) * 1.1
            computePads(pads, tm, 0.0, maxV, fmt)
            val chartH = (size.height - pads.bottom - pads.top).coerceAtLeast(1f)
            val slot = ((size.width - pads.left) / count).coerceAtLeast(1f)
            val barW = (slot * 0.38f).coerceAtLeast(1.5f)
            val yOf = { v: Double -> (pads.top + chartH * (1 - v.finiteOrZero() / maxV)).toFloat() }
            drawGrid(pads, tm, 0.0, maxV, fmt)
            for (i in 0 until count) {
                val base = pads.left + slot * i + slot * 0.1f
                val alpha = if (selected == null || selected == i) 1f else 0.45f
                val valA = cleanA[i]
                val valB = cleanB[i]
                drawRect(colorA.copy(alpha = alpha), Offset(base, yOf(valA)), Size(barW, (pads.top + chartH - yOf(valA)).coerceAtLeast(0f)))
                drawRect(colorB.copy(alpha = alpha), Offset(base + barW, yOf(valB)), Size(barW, (pads.top + chartH - yOf(valB)).coerceAtLeast(0f)))
            }
            drawXLabels(pads, tm, labels) { i -> pads.left + slot * i + slot / 2 }
            selected?.takeIf { it in 0 until count }?.let { i ->
                drawTooltip(
                    pads, tm,
                    "${labels.getOrElse(i) { "" }} · $nameA ${cleanA[i].safeRoundToInt()} · $nameB ${cleanB[i].safeRoundToInt()}",
                    pads.left + slot * i + slot / 2,
                )
            }
        }
        Row(Modifier.padding(start = 8.dp, top = 4.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
            LegendDot(colorA, nameA)
            LegendDot(colorB, nameB)
        }
    }
}

@Composable
fun DonutChart(slices: List<Pair<String, Double>>, modifier: Modifier = Modifier, valueFormatter: (Double) -> String) {
    val validSlices = remember(slices) { slices.filter { it.second.isFinite() && it.second > 0.0 } }
    val total = validSlices.sumOf { it.second }
    if (validSlices.isEmpty() || !total.isFinite() || total <= 0.0) {
        EmptyChart(modifier, 160.dp); return
    }
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(140.dp), contentAlignment = Alignment.Center) {
            Canvas(Modifier.size(140.dp)) {
                var start = -90f
                val stroke = 22.dp.toPx()
                validSlices.forEachIndexed { i, (_, v) ->
                    val sweep = (v / total * 360.0).toFloat().takeIf { it.isFinite() } ?: 0f
                    drawArc(
                        CortexColors.Palette[i % CortexColors.Palette.size], start, (sweep - 1.2f).coerceAtLeast(0.5f), false,
                        topLeft = Offset(stroke / 2, stroke / 2),
                        size = Size(size.width - stroke, size.height - stroke),
                        style = Stroke(stroke),
                    )
                    start += sweep
                }
            }
            Text(
                "${validSlices.size}\nitens",
                style = TextStyle(color = CortexColors.TextMuted, fontSize = 12.sp, textAlign = TextAlign.Center),
            )
        }
        Spacer(Modifier.width(12.dp))
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            validSlices.take(10).forEachIndexed { i, (name, v) ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.size(10.dp).clip(CircleShape).background(CortexColors.Palette[i % CortexColors.Palette.size]))
                    Spacer(Modifier.width(6.dp))
                    Text(
                        "$name  ${String.format(Locale.forLanguageTag("pt-BR"), "%.1f", (v / total * 100.0).finiteOrZero())}%",
                        style = TextStyle(color = CortexColors.TextPrimary, fontSize = 12.sp),
                    )
                }
                Text(
                    valueFormatter(v),
                    style = TextStyle(color = CortexColors.TextMuted, fontSize = 10.sp),
                    modifier = Modifier.padding(start = 16.dp),
                )
            }
        }
    }
}

@Composable
fun HorizontalBars(items: List<Pair<String, Double>>, valueFormatter: (Double) -> String, modifier: Modifier = Modifier) {
    val cleanItems = remember(items) { items.map { it.first to it.second.finiteOrZero() } }
    if (cleanItems.isEmpty()) {
        EmptyChart(modifier, 80.dp); return
    }
    val maxAbs = cleanItems.maxOf { abs(it.second) }.takeIf { it.isFinite() && it > 0.0 } ?: 1.0
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        cleanItems.forEach { (name, v) ->
            val ratio = (abs(v) / maxAbs).toFloat().let { if (it.isFinite()) it.coerceIn(0.02f, 1f) else 0.02f }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(name, style = TextStyle(color = CortexColors.TextPrimary, fontSize = 12.sp), modifier = Modifier.width(64.dp))
                Box(Modifier.weight(1f).height(14.dp)) {
                    Box(
                        Modifier
                            .fillMaxWidth(ratio)
                            .height(14.dp)
                            .clip(RoundedCornerShape(4.dp))
                            .background(CortexColors.signed(v))
                    )
                }
                Text(
                    valueFormatter(v),
                    style = TextStyle(color = CortexColors.signed(v), fontSize = 12.sp, textAlign = TextAlign.End),
                    modifier = Modifier.width(100.dp).padding(start = 6.dp),
                )
            }
        }
    }
}

@Composable
fun LegendDot(color: Color, label: String) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(10.dp).clip(CircleShape).background(color))
        Spacer(Modifier.width(4.dp))
        Text(label, style = TextStyle(color = CortexColors.TextMuted, fontSize = 11.sp))
    }
}

@Composable
fun EmptyChart(modifier: Modifier, height: Dp) {
    Box(modifier.fillMaxWidth().height(height), contentAlignment = Alignment.Center) {
        Text("Sem dados suficientes ainda", style = TextStyle(color = CortexColors.TextMuted, fontSize = 13.sp))
    }
}
