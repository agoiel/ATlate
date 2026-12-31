package com.manhwatranslator.core

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import kotlin.math.abs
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

    /** Компактный grayscale-отпечаток кадра (32×32) для перепроверки кандидатов dHash-кэша. */
    internal fun frameThumb(img: PixelImage, size: Int = 32): IntArray {
        val out = IntArray(size * size)
        if (img.width <= 0 || img.height <= 0) return out
        for (y in 0 until size) {
            val sy = ((y + 0.5f) * img.height / size).toInt().coerceIn(0, img.height - 1)
            val row = y * size
            for (x in 0 until size) {
                val sx = ((x + 0.5f) * img.width / size).toInt().coerceIn(0, img.width - 1)
                val c = img.at(sx, sy)
                out[row + x] = (((c shr 16) and 0xFF) * 299 + ((c shr 8) and 0xFF) * 587 + (c and 0xFF) * 114) / 1000
            }
        }
        return out
    }

    internal fun grayPatch(img: PixelImage, box: Box, size: Int = 16): IntArray? {
        if (img.width <= 0 || img.height <= 0) return null
        val x1 = box.x.toInt().coerceIn(0, img.width - 1)
        val y1 = box.y.toInt().coerceIn(0, img.height - 1)
        val x2 = box.x2.toInt().coerceIn(x1 + 1, img.width)
        val y2 = box.y2.toInt().coerceIn(y1 + 1, img.height)
        val bw = x2 - x1
        val bh = y2 - y1
        if (bw <= 0 || bh <= 0) return null
        val out = IntArray(size * size)
        for (y in 0 until size) {
            val sy = (y1 + ((y + 0.5f) * bh / size).toInt()).coerceIn(y1, y2 - 1)
            val row = y * size
            for (x in 0 until size) {
                val sx = (x1 + ((x + 0.5f) * bw / size).toInt()).coerceIn(x1, x2 - 1)
                val c = img.at(sx, sy)
                out[row + x] = (((c shr 16) and 0xFF) * 299 + ((c shr 8) and 0xFF) * 587 + (c and 0xFF) * 114) / 1000
            }
        }
        return out
    }

    internal fun framesMatch(
        oldThumb: IntArray,
        newThumb: IntArray,
        oldPatches: List<IntArray?>,
        newImg: PixelImage,
        boxes: List<Box>,
    ): Boolean {
        if (oldThumb.size != newThumb.size || oldThumb.isEmpty()) return false
        var sum = 0
        var big = 0
        for (i in oldThumb.indices) {
            val d = abs(oldThumb[i] - newThumb[i])
            sum += d
            if (d > 24) big++
        }
        if (sum.toDouble() / oldThumb.size > 6.0 || big.toDouble() / oldThumb.size > 0.025) return false
        if (boxes.isNotEmpty() && oldPatches.isNotEmpty()) {
            val n = min(boxes.size, oldPatches.size)
            for (idx in 0 until n) {
                val oldP = oldPatches[idx] ?: continue
                val side = sqrt(oldP.size.toDouble()).roundToInt().coerceAtLeast(1)
                val newP = grayPatch(newImg, boxes[idx], side) ?: return false
                if (newP.size != oldP.size) return false
                var pSum = 0
                var pBig = 0
                for (i in oldP.indices) {
                    val d = abs(oldP[i] - newP[i])
                    pSum += d
                    if (d > 25) pBig++
                }
                if (pSum.toDouble() / oldP.size > 6.0 || pBig.toDouble() / oldP.size > 0.05) return false
            }
        }
        return true
    }

    /** LRU-кэш результатов Full Vision: dHash как первичный фильтр + проверка кадра и локальных облаков. */
    class FrameCache(private val maxSize: Int = 20, private val maxDist: Int = DHASH_MAX_DIST) {
        private data class Key(val hash: Long, val scope: String, val thumbHash: Int)
        private class Entry(val bubbles: List<Bubble>, val thumb: IntArray?, val patches: List<IntArray?>)
        private val map = LinkedHashMap<Key, Entry>(maxSize + 1, 0.75f, true)

        @Synchronized
        fun get(hash: Long, scope: String, img: PixelImage? = null): List<Bubble>? {
            val cands = ArrayList<Pair<Int, Key>>()
            for (k in map.keys) {
                if (k.scope != scope) continue
                val d = hamming(k.hash, hash)
                if (d <= maxDist) cands.add(d to k)
            }
            if (cands.isEmpty()) return null
            cands.sortBy { it.first }
            val newThumb = img?.let { frameThumb(it) }
            for ((_, k) in cands) {
                val e = map[k] ?: continue
                if (img != null && e.thumb != null && newThumb != null) {
                    if (!framesMatch(e.thumb, newThumb, e.patches, img, e.bubbles.map { it.box })) continue
                }
                return e.bubbles.map { copyBubble(it) }
            }
            return null
        }

        @Synchronized
        fun put(hash: Long, scope: String, bubbles: List<Bubble>, img: PixelImage? = null) {
            val copied = bubbles.map { copyBubble(it) }
            val thumb = img?.let { frameThumb(it) }
            val patches = if (img != null) copied.map { grayPatch(img, it.box) } else emptyList()
            val key = Key(hash, scope, thumb?.contentHashCode() ?: 0)
            map[key] = Entry(copied, thumb, patches)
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

    data class FullJsonResult(
        val items: List<VisionItem>,
        val detected: String,
        val terms: List<GlossaryEntry>,
        val salvaged: Boolean = false,
    )

    /** Разобрать JSON-ответ Full Vision → (items, detectedLang, terms). */
    fun parseFullJson(raw: String): Triple<List<VisionItem>, String, List<GlossaryEntry>> {
        val r = parseFullJsonWithMeta(raw)
        return Triple(r.items, r.detected, r.terms)
    }

    /** Разобрать JSON-ответ Full Vision с признаком того, что JSON был оборван и спасён частично. */
    fun parseFullJsonWithMeta(raw: String): FullJsonResult {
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
        var salvagedDetected = ""
        var wasSalvaged = false
        val resolvedArr = arr ?: salvageTruncatedJson(raw)?.let { (a, lang) ->
            salvagedDetected = lang
            wasSalvaged = true
            a
        } ?: throw TranslateException(tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз."))

        val detected = (obj?.optString("source_language")?.trim()?.take(8).orEmpty()).ifBlank { salvagedDetected }
        val terms = ArrayList<GlossaryEntry>()
        val rawTerms = obj?.optJSONArray("terms")
        if (rawTerms != null) {
            for (i in 0 until rawTerms.length()) {
                val t = rawTerms.optJSONObject(i) ?: continue
                terms.add(GlossaryEntry(t.optString("source"), t.optString("target"), t.optString("note"), auto = true))
            }
        }

        val items = ArrayList<VisionItem>()
        for (i in 0 until resolvedArr.length()) {
            val it = resolvedArr.optJSONObject(i) ?: continue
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
        return FullJsonResult(items, detected, terms, salvaged = wasSalvaged)
    }

    /** Спасти уже закрытые объекты из оборванного JSON-массива Full Vision. */
    private fun salvageTruncatedJson(raw: String): Pair<JSONArray, String>? {
        val text = raw.trim().replace(Regex("^```(?:json)?|```$", RegexOption.MULTILINE), "").trim()
        val detected = Regex("\"source_language\"\\s*:\\s*\"([^\"]{1,8})\"")
            .find(text)?.groupValues?.getOrNull(1)?.trim().orEmpty()
        val arrMatch = Regex("\"items\"\\s*:\\s*\\[").find(text)
        var pos = arrMatch?.range?.last?.plus(1) ?: text.indexOf('[').let { if (it >= 0) it + 1 else -1 }
        if (pos < 0 || pos >= text.length) return null

        val out = JSONArray()
        val n = text.length
        while (pos < n) {
            while (pos < n && text[pos] in " \t\r\n,") pos++
            if (pos >= n || text[pos] != '{') break
            val start = pos
            var depth = 0
            var inStr = false
            var esc = false
            var end = -1
            while (pos < n) {
                val ch = text[pos]
                if (inStr) {
                    if (esc) esc = false
                    else if (ch == '\\') esc = true
                    else if (ch == '"') inStr = false
                } else {
                    when (ch) {
                        '"' -> inStr = true
                        '{' -> depth++
                        '}' -> {
                            depth--
                            if (depth == 0) { end = pos + 1; pos++; break }
                        }
                    }
                }
                pos++
            }
            if (end < 0) break
            try {
                out.put(JSONObject(text.substring(start, end)))
            } catch (_: Exception) {
                break
            }
        }
        return if (out.length() > 0) out to detected else null
    }

    private fun channelStd(vals: List<Int>): Double {
        val m = vals.sum().toDouble() / vals.size
        var v = 0.0
        for (x in vals) {
            val d = x - m
            v += d * d
        }
        return sqrt(v / vals.size)
    }

    internal fun sampleBg(img: PixelImage?, box: Box, sfx: Boolean): Pair<String, Int> {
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
            rs.add((px shr 16) and 0xFF)
            gs.add((px shr 8) and 0xFF)
            bs.add(px and 0xFF)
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
        // Считаем std поканально (по пикселям внутри R, G, B), чтобы однородные цветные плашки не считались «free»
        val std = (channelStd(rs) + channelStd(gs) + channelStd(bs)) / 3.0
        val color = (0xFF shl 24) or (r shl 16) or (g shl 8) or b
        val kind = when {
            sfx || std > 52.0 -> "free"
            luma >= 195.0 -> "bubble"
            else -> "box"
        }
        return kind to color
    }

    /**
     * Подтянуть приблизительную рамку Full Vision к реальному контуру облака по пикселям
     * (ограниченный flood-fill по цвету фона облака). При утечке на белый фон страницы или
     * сильном расхождении площади/IoU безопасно возвращает исходный [box].
     */
    fun snapToBubble(img: PixelImage?, box: Box, bgColor: Int, tol: Int = 75): Box {
        if (img == null || img.width <= 0 || img.height <= 0 || box.w < 16f || box.h < 16f) return box
        val padX = min(80, max(16, (box.w * 0.4f).toInt()))
        val padY = min(80, max(16, (box.h * 0.4f).toInt()))
        val wx1 = max(0, box.x.toInt() - padX)
        val wy1 = max(0, box.y.toInt() - padY)
        val wx2 = min(img.width, box.x2.toInt() + padX)
        val wy2 = min(img.height, box.y2.toInt() + padY)
        val ww = wx2 - wx1
        val wh = wy2 - wy1
        if (ww < 8 || wh < 8) return box

        val step = max(1, max(ww, wh) / 160)
        val gw = (ww + step - 1) / step
        val gh = (wh + step - 1) / step
        if (gw < 4 || gh < 4) return box

        val br = (bgColor shr 16) and 0xFF
        val bg = (bgColor shr 8) and 0xFF
        val bb = bgColor and 0xFF
        val mask = BooleanArray(gw * gh)
        for (gy in 0 until gh) {
            val py = wy1 + gy * step
            val row = gy * gw
            for (gx in 0 until gw) {
                val px = img.at(wx1 + gx * step, py)
                val r = (px shr 16) and 0xFF
                val g = (px shr 8) and 0xFF
                val b = px and 0xFF
                mask[row + gx] = abs(r - br) + abs(g - bg) + abs(b - bb) <= tol
            }
        }

        val bx1 = ((box.x - wx1) / step).toInt().coerceIn(0, gw - 1)
        val by1 = ((box.y - wy1) / step).toInt().coerceIn(0, gh - 1)
        val bx2 = ((box.x2 - wx1 + step - 1) / step).toInt().coerceIn(bx1 + 1, gw)
        val by2 = ((box.y2 - wy1 + step - 1) / step).toInt().coerceIn(by1 + 1, gh)
        val boxCells = (bx2 - bx1) * (by2 - by1)
        var boxBg = 0
        for (gy in by1 until by2) {
            val row = gy * gw
            for (gx in bx1 until bx2) if (mask[row + gx]) boxBg++
        }
        if (boxCells <= 0 || boxBg < max(4, (boxCells * 0.15f).toInt())) return box

        val visited = BooleanArray(gw * gh)
        val qx = IntArray(gw * gh)
        val qy = IntArray(gw * gh)
        var bestInBox = -1
        var bestMinX = 0
        var bestMinY = 0
        var bestMaxX = 0
        var bestMaxY = 0
        var bestTouches = 4

        for (sy in by1 until by2) {
            for (sx in bx1 until bx2) {
                val sIdx = sy * gw + sx
                if (visited[sIdx] || !mask[sIdx]) continue
                var head = 0
                var tail = 0
                visited[sIdx] = true
                qx[tail] = sx; qy[tail] = sy; tail++
                var inBox = 0
                var minX = sx; var maxX = sx
                var minY = sy; var maxY = sy
                var tTop = false; var tBot = false; var tLeft = false; var tRight = false
                while (head < tail) {
                    val cx = qx[head]; val cy = qy[head]; head++
                    if (cx in bx1 until bx2 && cy in by1 until by2) inBox++
                    if (cx < minX) minX = cx
                    if (cx > maxX) maxX = cx
                    if (cy < minY) minY = cy
                    if (cy > maxY) maxY = cy
                    if (cy == 0) tTop = true
                    if (cy == gh - 1) tBot = true
                    if (cx == 0) tLeft = true
                    if (cx == gw - 1) tRight = true
                    if (cy > 0) {
                        val ni = (cy - 1) * gw + cx
                        if (!visited[ni] && mask[ni]) { visited[ni] = true; qx[tail] = cx; qy[tail] = cy - 1; tail++ }
                    }
                    if (cy + 1 < gh) {
                        val ni = (cy + 1) * gw + cx
                        if (!visited[ni] && mask[ni]) { visited[ni] = true; qx[tail] = cx; qy[tail] = cy + 1; tail++ }
                    }
                    if (cx > 0) {
                        val ni = cy * gw + (cx - 1)
                        if (!visited[ni] && mask[ni]) { visited[ni] = true; qx[tail] = cx - 1; qy[tail] = cy; tail++ }
                    }
                    if (cx + 1 < gw) {
                        val ni = cy * gw + (cx + 1)
                        if (!visited[ni] && mask[ni]) { visited[ni] = true; qx[tail] = cx + 1; qy[tail] = cy; tail++ }
                    }
                }
                val touches = (if (tTop) 1 else 0) + (if (tBot) 1 else 0) + (if (tLeft) 1 else 0) + (if (tRight) 1 else 0)
                if (inBox > bestInBox) {
                    bestInBox = inBox
                    bestMinX = minX; bestMinY = minY
                    bestMaxX = maxX; bestMaxY = maxY
                    bestTouches = touches
                }
            }
        }
        if (bestInBox <= 0 || bestTouches >= 3) return box

        var sx1 = (wx1 + bestMinX * step).toFloat()
        var sy1 = (wy1 + bestMinY * step).toFloat()
        val sx2 = min(wx2, wx1 + (bestMaxX + 1) * step).toFloat()
        val sy2 = min(wy2, wy1 + (bestMaxY + 1) * step).toFloat()
        var sw = sx2 - sx1
        var sh = sy2 - sy1
        val inset = min(4f, min(sw, sh) * 0.04f)
        if (sw > inset * 2f + 6f && sh > inset * 2f + 6f) {
            sx1 += inset; sy1 += inset
            sw -= inset * 2f; sh -= inset * 2f
        }
        val snapped = Box(sx1, sy1, sw, sh)
        val origArea = box.w * box.h
        val snapArea = snapped.w * snapped.h
        if (snapArea < origArea * 0.35f || snapArea > origArea * 1.85f) return box
        if (iou(box, snapped) < 0.35f) return box
        return snapped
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
            var box = Box(x, y, bw, bh)
            val (sampledKind, bg) = sampleBg(img, box, it.sfx)
            if (!screen && !it.sfx && (sampledKind == "bubble" || sampledKind == "box") && img != null) {
                box = snapToBubble(img, box, bg)
            }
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

    private fun textSimilarity(a: String, b: String): Float {
        val sa = a.lowercase().filterNot { it.isWhitespace() }
        val sb = b.lowercase().filterNot { it.isWhitespace() }
        if (sa.isEmpty() || sb.isEmpty()) return 0f
        if (sa == sb) return 1f
        if (sa in sb || sb in sa) return min(sa.length, sb.length).toFloat() / max(sa.length, sb.length)
        if (sa.length < 2 || sb.length < 2) return 0f
        val ga = HashSet<String>(sa.length)
        for (i in 0 until sa.length - 1) ga.add(sa.substring(i, i + 2))
        val gb = HashSet<String>(sb.length)
        for (i in 0 until sb.length - 1) gb.add(sb.substring(i, i + 2))
        var inter = 0
        for (g in ga) if (g in gb) inter++
        val union = ga.size + gb.size - inter
        return if (union > 0) inter.toFloat() / union else 0f
    }

    /** Расстояние от блока до ближайшего внутреннего стыка тайла (бесконечность, если стыков нет). */
    fun tileSeamMargin(box: Box, tileY1: Int, tileY2: Int, imgHeight: Int): Float {
        var margin = Float.POSITIVE_INFINITY
        if (tileY1 > 0) margin = min(margin, max(0f, box.y - tileY1))
        if (tileY2 < imgHeight) margin = min(margin, max(0f, tileY2 - box.y2))
        return margin
    }

    /** Убрать дубликаты облаков на стыках вертикальных тайлов вебтуна. */
    fun dedupeBubbles(
        bubbles: List<Bubble>,
        iouThreshold: Float = 0.45f,
        tileMeta: List<Pair<Int, Float>>? = null,
    ): List<Bubble> {
        val kept = ArrayList<Bubble>()
        val keptMeta = ArrayList<Pair<Int, Float>>()
        for (idx in bubbles.indices) {
            val b = bubbles[idx]
            val meta = if (tileMeta != null && idx < tileMeta.size) tileMeta[idx] else (-1 to Float.POSITIVE_INFINITY)
            var dupIdx = -1
            for (i in kept.indices) {
                val prev = kept[i]
                val overlap = iou(b.box, prev.box)
                if (overlap < iouThreshold) continue
                val sameTile = tileMeta != null && meta.first >= 0 && meta.first == keptMeta[i].first
                if (sameTile && overlap < 0.75f) {
                    val sim = max(textSimilarity(b.text, prev.text), textSimilarity(b.translation, prev.translation))
                    if (sim < 0.4f) continue
                }
                dupIdx = i
                break
            }
            if (dupIdx < 0) {
                kept.add(b)
                keptMeta.add(meta)
            } else {
                val prev = kept[dupIdx]
                val prevCut = keptMeta[dupIdx].second < 12f
                val curCut = meta.second < 12f
                val curRich = b.translation.length + b.text.length
                val prevRich = prev.translation.length + prev.text.length
                val better = (!curCut && prevCut) || (curCut == prevCut && curRich > prevRich)
                if (better) {
                    kept[dupIdx] = b
                    keptMeta[dupIdx] = meta
                }
            }
        }
        return kept
    }
}
