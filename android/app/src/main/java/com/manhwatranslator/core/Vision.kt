package com.manhwatranslator.core

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * Подготовка изображений и разбор ответов для Vision-режима ИИ-переводчиков.
 *
 * - [CONTEXT] (Set-of-Mark): рисует пронумерованные рамки [1]..[N] поверх копии страницы.
 * - [FULL] (Полный Vision без OCR): чистая страница (или вертикальные тайлы для длинных лент),
 *   модель сама возвращает координаты 0..1000, оригинал, перевод и флаг SFX.
 */
object Vision {
    const val OFF = "off"
    const val CONTEXT = "context"
    const val FULL = "full"

    const val MAX_SIDE = 1280
    const val JPEG_QUALITY = 82
    const val TILE_HEIGHT = 1600
    const val TILE_OVERLAP = 160
    const val DHASH_MAX_DIST = 4

    data class VisionItem(
        val box: List<Float>,
        val orig: String,
        val tr: String,
        val sfx: Boolean = false,
    )

    fun normalizeMode(mode: String?): String = when (mode?.trim()?.lowercase()) {
        CONTEXT -> CONTEXT
        FULL -> FULL
        else -> OFF
    }

    /** Итоговый Vision-режим с учётом поддержки ИИ и настройки «Использовать Vision в режиме Live». */
    fun effectiveMode(mode: String?, usesLlm: Boolean, live: Boolean, visionInLive: Boolean): String {
        if (!usesLlm) return OFF
        if (live && !visionInLive) return OFF
        return normalizeMode(mode)
    }

    /** 64-битный dHash из массива яркостей 9×8 (чистая функция — тестируется на JVM без Bitmap). */
    fun dhashFromGray(gray: IntArray): Long {
        if (gray.size < 72) return 0L
        var bits = 0L
        for (y in 0 until 8) {
            val row = y * 9
            for (x in 0 until 8) {
                if (gray[row + x] < gray[row + x + 1]) {
                    bits = bits or (1L shl (y * 8 + x))
                }
            }
        }
        return bits
    }

    /** 64-битный перцептивный dHash кадра (9×8 grayscale) для кэширования Full Vision. */
    fun dhash(bmp: Bitmap): Long {
        val small = Bitmap.createScaledBitmap(bmp, 9, 8, true)
        val px = IntArray(72)
        small.getPixels(px, 0, 9, 0, 0, 9, 8)
        if (small !== bmp) small.recycle()
        val gray = IntArray(72) { i ->
            val c = px[i]
            (Color.red(c) * 299 + Color.green(c) * 587 + Color.blue(c) * 114) / 1000
        }
        return dhashFromGray(gray)
    }

    /** Расстояние Хэмминга между двумя 64-битными dHash. */
    fun hamming(a: Long, b: Long): Int = java.lang.Long.bitCount(a xor b)

    fun copyBubble(b: Bubble): Bubble = Bubble(b.box, b.lines, b.text).also {
        it.kind = b.kind
        it.bgColor = b.bgColor
        it.translation = b.translation
        it.skipReason = b.skipReason
        it.lang = b.lang
        it.angle = b.angle
        it.tiltW = b.tiltW
        it.tiltH = b.tiltH
        it.tiltCx = b.tiltCx
        it.tiltCy = b.tiltCy
        it.tiltLineH = b.tiltLineH
    }

    /** LRU-кэш результатов Full Vision по перцептивному dHash кадра (защищает от повторной траты токенов). */
    class FrameCache(private val maxSize: Int = 20, private val maxDist: Int = DHASH_MAX_DIST) {
        private data class Key(val hash: Long, val scope: String)
        private val map = LinkedHashMap<Key, List<Bubble>>(maxSize + 1, 0.75f, true)

        @Synchronized
        fun get(hash: Long, scope: String): List<Bubble>? {
            var bestKey: Key? = null
            var bestDist = maxDist + 1
            for (k in map.keys) {
                if (k.scope != scope) continue
                val d = hamming(k.hash, hash)
                if (d <= maxDist && d < bestDist) {
                    bestDist = d
                    bestKey = k
                    if (d == 0) break
                }
            }
            val found = bestKey?.let { map[it] } ?: return null
            return found.map { copyBubble(it) }
        }

        @Synchronized
        fun put(hash: Long, scope: String, bubbles: List<Bubble>) {
            map[Key(hash, scope)] = bubbles.map { copyBubble(it) }
            while (map.size > maxSize) {
                val it = map.entries.iterator()
                if (it.hasNext()) { it.next(); it.remove() } else break
            }
        }

        @Synchronized
        fun clear() = map.clear()
    }

    /** Диапазоны (yStart, yEnd) для вертикальной нарезки длинных вебтун-лент (h > 2.5 * w). */
    fun sliceRanges(width: Int, height: Int, tileHeight: Int = TILE_HEIGHT, overlap: Int = TILE_OVERLAP): List<Pair<Int, Int>> {
        if (height <= max((width * 2.5f).toInt(), tileHeight + overlap)) {
            return listOf(0 to height)
        }
        val step = max(200, tileHeight - overlap)
        val out = ArrayList<Pair<Int, Int>>()
        var y = 0
        while (y < height) {
            val y2 = min(height, y + tileHeight)
            out.add(y to y2)
            if (y2 >= height) break
            y += step
        }
        return out
    }

    private fun scaleBitmap(bmp: Bitmap, maxSide: Int): Pair<Bitmap, Float> {
        val longest = max(bmp.width, bmp.height).coerceAtLeast(1)
        if (maxSide > 0 && longest > maxSide) {
            val scale = maxSide.toFloat() / longest
            val nw = max(1, (bmp.width * scale).roundToInt())
            val nh = max(1, (bmp.height * scale).roundToInt())
            return Bitmap.createScaledBitmap(bmp, nw, nh, true) to scale
        }
        return bmp to 1f
    }

    private fun encodeJpeg(bmp: Bitmap, quality: Int = JPEG_QUALITY): ByteArray {
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, quality, out)
        return out.toByteArray()
    }

    /** Сжать чистую страницу в JPEG для режима Full Vision. */
    fun prepareFullImage(bmp: Bitmap, maxSide: Int = MAX_SIDE, quality: Int = JPEG_QUALITY): ByteArray {
        val (scaled, _) = scaleBitmap(bmp, maxSide)
        return try {
            encodeJpeg(scaled, quality)
        } finally {
            if (scaled !== bmp) scaled.recycle()
        }
    }

    /** Нарисовать пронумерованные рамки [1]..[N] поверх копии страницы (Set-of-Mark) и сжать в JPEG. */
    fun prepareContextImage(bmp: Bitmap, boxes: List<Box>, maxSide: Int = MAX_SIDE, quality: Int = JPEG_QUALITY): ByteArray {
        val (scaled, scale) = scaleBitmap(bmp, maxSide)
        if (boxes.isEmpty()) {
            return try {
                encodeJpeg(scaled, quality)
            } finally {
                if (scaled !== bmp) scaled.recycle()
            }
        }
        val canvasBmp = scaled.copy(Bitmap.Config.ARGB_8888, true)
        if (scaled !== bmp) scaled.recycle()
        return try {
            val canvas = Canvas(canvasBmp)
            val cw = canvasBmp.width.toFloat()
            val ch = canvasBmp.height.toFloat()
            val stroke = max(2f, min(cw, ch) / 360f)

            val whiteStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE
                color = Color.WHITE
                strokeWidth = stroke + 2f
            }
            val redStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE
                color = Color.rgb(220, 38, 38)
                strokeWidth = stroke
            }
            val badgeBg = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.FILL
                color = Color.rgb(220, 38, 38)
            }
            val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.WHITE
                textSize = max(14f, min(cw, ch) / 42f)
                isFakeBoldText = true
            }
            val fm = textPaint.fontMetrics
            val padX = 5f
            val padY = 3f

            boxes.forEachIndexed { idx, b ->
                val x1 = (b.x * scale).coerceIn(0f, cw - 1f)
                val y1 = (b.y * scale).coerceIn(0f, ch - 1f)
                val x2 = (b.x2 * scale).coerceIn(x1 + 1f, cw - 1f)
                val y2 = (b.y2 * scale).coerceIn(y1 + 1f, ch - 1f)
                val rect = RectF(x1, y1, x2, y2)
                canvas.drawRect(rect, whiteStroke)
                canvas.drawRect(rect, redStroke)

                val label = (idx + 1).toString()
                val tw = textPaint.measureText(label)
                val th = fm.descent - fm.ascent
                val bw = tw + padX * 2f
                val bh = th + padY * 2f
                val lx = x1.coerceIn(0f, max(0f, cw - bw))
                val ly = if (y1 >= bh) y1 - bh else y1.coerceIn(0f, max(0f, ch - bh))
                canvas.drawRect(lx, ly, lx + bw, ly + bh, badgeBg)
                canvas.drawText(label, lx + padX, ly + padY - fm.ascent, textPaint)
            }
            encodeJpeg(canvasBmp, quality)
        } finally {
            canvasBmp.recycle()
        }
    }

    /** Разобрать JSON-ответ Full Vision → (items, detectedLang, terms). */
    fun parseFullJson(raw: String): Triple<List<VisionItem>, String, List<GlossaryEntry>> {
        var text = raw.trim().replace(Regex("^```(?:json)?|```$", RegexOption.MULTILINE), "").trim()
        fun parseRoot(t: String): Pair<JSONArray?, JSONObject?> =
            if (t.startsWith("[")) JSONArray(t) to null
            else JSONObject(t).let { o ->
                val arr = o.optJSONArray("items") ?: run {
                    var found: JSONArray? = null
                    val keys = o.keys()
                    while (keys.hasNext()) {
                        val k = keys.next()
                        if (k != "terms") {
                            val cand = o.optJSONArray(k)
                            if (cand != null) { found = cand; break }
                        }
                    }
                    found
                }
                arr to o
            }
        val (arr, obj) = try {
            parseRoot(text)
        } catch (_: Exception) {
            val m = Regex("\\{.*\\}|\\[.*\\]", RegexOption.DOT_MATCHES_ALL).find(text)
            text = m?.value ?: ""
            try { parseRoot(text) } catch (_: Exception) { null to null }
        }
        if (arr == null) throw TranslateException(tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз."))

        val detected = obj?.optString("source_language")?.trim()?.take(8).orEmpty()
        val terms = ArrayList<GlossaryEntry>()
        val rawTerms = obj?.optJSONArray("terms")
        if (rawTerms != null) {
            for (i in 0 until rawTerms.length()) {
                val t = rawTerms.optJSONObject(i) ?: continue
                terms.add(GlossaryEntry(t.optString("source"), t.optString("target"), t.optString("note"), auto = true))
            }
        }

        val items = ArrayList<VisionItem>()
        for (i in 0 until arr.length()) {
            val it = arr.optJSONObject(i) ?: continue
            val bArr = it.optJSONArray("box") ?: it.optJSONArray("bbox") ?: continue
            if (bArr.length() != 4) continue
            val coords = listOf(
                bArr.optDouble(0, Double.NaN).toFloat(),
                bArr.optDouble(1, Double.NaN).toFloat(),
                bArr.optDouble(2, Double.NaN).toFloat(),
                bArr.optDouble(3, Double.NaN).toFloat(),
            )
            if (coords.any { it.isNaN() }) continue
            val orig = it.optString("orig").ifBlank { it.optString("original").ifBlank { it.optString("text") } }.trim()
            val trText = it.optString("tr").ifBlank { it.optString("translation") }.trim()
            if (orig.isEmpty() && trText.isEmpty()) continue
            items.add(VisionItem(coords, orig, trText, it.optBoolean("sfx", false)))
        }
        return Triple(items, detected, terms)
    }

    private fun sampleBg(img: PixelImage?, box: Box, sfx: Boolean): Pair<String, Int> {
        if (img == null || img.width <= 0 || img.height <= 0) {
            return (if (sfx) "free" else "bubble") to Color.WHITE
        }
        val x1 = box.x.toInt().coerceIn(0, img.width - 1)
        val y1 = box.y.toInt().coerceIn(0, img.height - 1)
        val x2 = box.x2.toInt().coerceIn(x1 + 1, img.width)
        val y2 = box.y2.toInt().coerceIn(y1 + 1, img.height)
        val rs = ArrayList<Int>()
        val gs = ArrayList<Int>()
        val bs = ArrayList<Int>()
        fun add(px: Int) {
            rs.add(Color.red(px))
            gs.add(Color.green(px))
            bs.add(Color.blue(px))
        }
        val stepX = max(1, (x2 - x1) / 16)
        val stepY = max(1, (y2 - y1) / 16)
        var x = x1
        while (x < x2) { add(img.at(x, y1)); add(img.at(x, y2 - 1)); x += stepX }
        var y = y1
        while (y < y2) { add(img.at(x1, y)); add(img.at(x2 - 1, y)); y += stepY }
        if (rs.isEmpty()) return (if (sfx) "free" else "bubble") to Color.WHITE
        rs.sort(); gs.sort(); bs.sort()
        val r = rs[rs.size / 2]
        val g = gs[gs.size / 2]
        val b = bs[bs.size / 2]
        val luma = 0.299 * r + 0.587 * g + 0.114 * b
        val mean = (rs.sum() + gs.sum() + bs.sum()).toDouble() / (rs.size * 3)
        var variance = 0.0
        for (i in rs.indices) {
            variance += (rs[i] - mean) * (rs[i] - mean) + (gs[i] - mean) * (gs[i] - mean) + (bs[i] - mean) * (bs[i] - mean)
        }
        val std = sqrt(variance / (rs.size * 3))
        val color = Color.rgb(r, g, b)
        val kind = when {
            sfx || std > 52.0 -> "free"
            luma >= 195.0 -> "bubble"
            else -> "box"
        }
        return kind to color
    }

    /** Преобразовать элементы Full Vision (координаты 0..1000) в список Bubble. */
    fun parseBoxes(
        items: List<VisionItem>,
        width: Int,
        height: Int,
        yOffset: Int = 0,
        img: PixelImage? = null,
        skipSfx: Boolean = false,
        defaultLang: SourceLang = Languages.src("en"),
        screen: Boolean = false,
    ): List<Bubble> {
        if (width <= 0 || height <= 0) return emptyList()
        val out = ArrayList<Bubble>()
        for (it in items) {
            if (skipSfx && it.sfx) continue
            if (it.box.size != 4) continue
            var ymin = it.box[0]
            var xmin = it.box[1]
            var ymax = it.box[2]
            var xmax = it.box[3]
            if (ymin > ymax) { val t = ymin; ymin = ymax; ymax = t }
            if (xmin > xmax) { val t = xmin; xmin = xmax; xmax = t }
            ymin = ymin.coerceIn(0f, 1000f)
            ymax = ymax.coerceIn(0f, 1000f)
            xmin = xmin.coerceIn(0f, 1000f)
            xmax = xmax.coerceIn(0f, 1000f)
            val x = xmin * width / 1000f
            val y = ymin * height / 1000f + yOffset
            val bw = (xmax - xmin) * width / 1000f
            val bh = (ymax - ymin) * height / 1000f
            if (bw < 6f || bh < 6f) continue
            val box = Box(x, y, bw, bh)
            val (sampledKind, bg) = sampleBg(img, box, it.sfx)
            val text = it.orig.ifBlank { it.tr }
            val line = TextLine(box, text)
            val b = Bubble(box, listOf(line), text)
            b.kind = if (screen) "screen" else sampledKind
            b.bgColor = bg
            b.translation = it.tr
            b.lang = if (it.orig.isNotBlank()) Languages.detect(it.orig, defaultLang).code else defaultLang.code
            out.add(b)
        }
        return out
    }

    private fun iou(a: Box, b: Box): Float {
        val ix1 = max(a.x, b.x)
        val iy1 = max(a.y, b.y)
        val ix2 = min(a.x2, b.x2)
        val iy2 = min(a.y2, b.y2)
        if (ix2 <= ix1 || iy2 <= iy1) return 0f
        val inter = (ix2 - ix1) * (iy2 - iy1)
        val area = a.w * a.h + b.w * b.h - inter
        return if (area > 0f) inter / area else 0f
    }

    /** Убрать дубликаты облаков на стыках вертикальных тайлов вебтуна. */
    fun dedupeBubbles(bubbles: List<Bubble>, iouThreshold: Float = 0.45f): List<Bubble> {
        val kept = ArrayList<Bubble>()
        for (b in bubbles) {
            val dupIdx = kept.indexOfFirst { iou(b.box, it.box) >= iouThreshold }
            if (dupIdx < 0) {
                kept.add(b)
            } else if (b.translation.length + b.text.length > kept[dupIdx].translation.length + kept[dupIdx].text.length) {
                kept[dupIdx] = b
            }
        }
        return kept
    }
}
