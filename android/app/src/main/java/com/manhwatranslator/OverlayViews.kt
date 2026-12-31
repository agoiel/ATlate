package com.manhwatranslator

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.util.TypedValue
import android.view.View
import com.manhwatranslator.core.Bubble
import com.manhwatranslator.core.DebugInfo
import com.manhwatranslator.core.PassInfo
import com.manhwatranslator.core.trf
import kotlin.math.max
import kotlin.math.min

// ==================================================================== плашки с переводом

/** Рисует плашки с переводом. Используется и поверх экрана, и на переведённом скриншоте. */
class PlateRenderer(private val ctx: Context) {
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val paint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD) }
    private val minFontPx = ctx.dpF(8f)

    /** Прямая рамка плашки облака на экране (без поворота) — там, где её можно коснуться. */
    fun plateRect(b: Bubble, ox: Float, oy: Float, maxFontPx: Float): RectF = geometry(b, ox, oy, maxFontPx, 1f).first

    /** Рамка плашки, текст и его ширина — общие для рисования и для области касания. */
    private fun geometry(b: Bubble, ox: Float, oy: Float, maxFontPx: Float, scale: Float): Triple<RectF, StaticLayout, Int> {
        val screen = b.kind == "screen"
        val pad = if (screen) ctx.dpF(2f) * scale else max(ctx.dpF(3f) * scale, 0.35f * b.lineHeight)
        // наклонённый текст: плашка берёт настоящие размеры и центр текста (прямая рамка
        // наклонённой строки заметно больше её самой) и рисуется под тем же углом
        val tilted = b.tilted
        val bw = if (tilted) b.tiltW else b.box.w
        val bh = if (tilted) b.tiltH else b.box.h
        // в манхве русский текст длиннее корейского — даём плашке стать шире;
        // обычный текст на экране закрываем точно по месту
        val w = if (screen) max(bw + 2 * pad, ctx.dpF(24f) * scale)
        else max(max(bw + 2 * pad, bw * 1.3f), ctx.dpF(48f) * scale)
        var h = bh + 2 * pad
        val cx = ox + (if (tilted) b.tiltCx else b.box.cx)
        val cy = oy + (if (tilted) b.tiltCy else b.box.cy)
        val textW = max(10, (w - 2 * ctx.dpF(3f) * scale).toInt())
        // на экране шрифт подбираем под высоту исходной строки
        val maxSize = if (screen) min(maxFontPx * scale, max(b.lineHeight * 0.9f, ctx.dpF(9f) * scale)) else maxFontPx * scale
        var size = maxSize
        var layout = makeLayout(b.translation, textW, size)
        while (layout.height > h - ctx.dpF(4f) * scale && size > minFontPx * scale) {
            size -= scale
            layout = makeLayout(b.translation, textW, size)
        }
        h = max(h, layout.height + ctx.dpF(6f) * scale)
        return Triple(RectF(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), layout, textW)
    }

    /** [scale] — во сколько раз пиксели картинки крупнее пикселей экрана (для скриншота). */
    fun draw(c: Canvas, bubbles: List<Bubble>, ox: Float, oy: Float, maxFontPx: Float, scale: Float = 1f) {
        for (b in bubbles) {
            if (b.translation.isBlank()) continue
            val screen = b.kind == "screen"
            val (rect, layout, textW) = geometry(b, ox, oy, maxFontPx, scale)
            val w = rect.width()
            val h = rect.height()
            val cx = rect.centerX()
            val cy = rect.centerY()
            val tilted = b.tilted
            val bg = b.bgColor
            val lum = 0.299 * Color.red(bg) + 0.587 * Color.green(bg) + 0.114 * Color.blue(bg)
            if (screen) {
                fill.color = Color.argb(250, Color.red(bg), Color.green(bg), Color.blue(bg))
                paint.color = if (lum > 140) Color.rgb(15, 15, 15) else Color.rgb(250, 250, 250)
            } else if (b.kind == "free") {
                fill.color = Color.argb(235, 20, 20, 20)
                paint.color = Color.WHITE
            } else {
                fill.color = Color.argb(255, Color.red(bg), Color.green(bg), Color.blue(bg))
                paint.color = if (lum > 140) Color.rgb(15, 15, 15) else Color.rgb(250, 250, 250)
            }
            val radius = ctx.dpF(if (screen) 3f else 8f) * scale
            c.save()
            // у Canvas плюс — по часовой стрелке, у нас — против
            if (tilted) c.rotate(-b.angle, cx, cy)
            c.drawRoundRect(rect, radius, radius, fill)
            c.translate(rect.left + (w - textW) / 2, rect.top + (h - layout.height) / 2)
            layout.draw(c)
            c.restore()
        }
    }

    private fun makeLayout(text: String, width: Int, size: Float): StaticLayout {
        paint.textSize = size
        return StaticLayout.Builder.obtain(text, 0, text.length, paint, width)
            .setAlignment(Layout.Alignment.ALIGN_CENTER)
            .setIncludePad(false)
            .build()
    }
}

// ==================================================================== перевод поверх облаков

/** Рисует плашки с переводом поверх облаков и рамку зоны. Не перехватывает касания. */
class TranslationView(ctx: Context) : View(ctx) {
    private var bubbles: List<Bubble> = emptyList()
    /** Режим разработчика: рамки строк, найденных каждым проходом */
    private var passes: List<PassInfo> = emptyList()
    private val boxPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = ctx.dpF(1.5f)
    }
    private var region = Rect()
    private var maxFontPx = ctx.dpF(16f)
    private val renderer = PlateRenderer(ctx)
    private val loc = IntArray(2)
    private var frame: Rect? = null
    private val framePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = ctx.dpF(3f)
        color = Brand.SAND
        pathEffect = android.graphics.DashPathEffect(floatArrayOf(ctx.dpF(12f), ctx.dpF(8f)), 0f)
    }
    private val frameFill = Paint().apply { color = Color.argb(40, 172, 134, 83) }
    private val labelBg = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Brand.INK }
    private val labelText = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Brand.CREAM
        textSize = ctx.dpF(13f)
        typeface = Fonts.medium
    }
    private val hideFrame = Runnable { frame = null; invalidate() }
    /** «Слова на экране»: плашка этого облака на время спрятана, слово [mark] обведено (координаты картинки). */
    private var peekIndex = -1
    private var mark: RectF? = null
    private val markStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = ctx.dpF(2f)
        color = Color.rgb(217, 178, 124)
    }
    private val markFill = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.argb(60, 217, 178, 124) }

    val hasContent: Boolean get() = bubbles.any { it.translation.isNotBlank() }
    val shownBubbles: List<Bubble> get() = bubbles

    /** Рамки плашек на экране (в координатах экрана) — там их можно коснуться. Номер — как в [shownBubbles]. */
    fun plateRects(): List<Pair<Int, RectF>> {
        val out = ArrayList<Pair<Int, RectF>>()
        bubbles.forEachIndexed { i, b ->
            if (b.translation.isBlank()) return@forEachIndexed
            val r = renderer.plateRect(b, region.left.toFloat(), region.top.toFloat(), maxFontPx)
            // плашка наклонённого текста повёрнута — берём и рамку самого облака
            r.union(region.left + b.box.x, region.top + b.box.y, region.left + b.box.x2, region.top + b.box.y2)
            out.add(i to r)
        }
        return out
    }

    fun peek(index: Int, word: RectF) {
        peekIndex = index
        mark = RectF(word)
        invalidate()
    }

    fun unpeek() {
        if (peekIndex < 0 && mark == null) return
        peekIndex = -1
        mark = null
        invalidate()
    }

    fun show(bubbles: List<Bubble>, region: Rect, maxFontSp: Int, debugPasses: List<PassInfo> = emptyList()) {
        this.bubbles = bubbles
        this.passes = debugPasses
        this.region = Rect(region)
        this.maxFontPx = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, maxFontSp.toFloat(), context.resources.displayMetrics)
        invalidate()
    }

    fun clear() {
        bubbles = emptyList()
        passes = emptyList()
        peekIndex = -1
        mark = null
        invalidate()
    }

    /** Показать рамку текущей зоны на пару секунд. */
    fun showFrame(r: Rect, ms: Long = 2500) {
        frame = Rect(r)
        removeCallbacks(hideFrame)
        postDelayed(hideFrame, ms)
        invalidate()
    }

    override fun onDraw(c: Canvas) {
        getLocationOnScreen(loc)
        frame?.let { f ->
            val rf = RectF((f.left - loc[0]).toFloat(), (f.top - loc[1]).toFloat(),
                (f.right - loc[0]).toFloat(), (f.bottom - loc[1]).toFloat())
            c.drawRect(rf, frameFill)
            c.drawRect(rf, framePaint)
            val label = trf("Зона перевода · %s×%s", f.width(), f.height())
            val tw = labelText.measureText(label)
            val pad = context.dpF(10f)
            val top = max(rf.top + context.dpF(8f), context.dpF(8f))
            val pill = RectF(rf.left + context.dpF(8f), top, rf.left + context.dpF(8f) + tw + 2 * pad, top + context.dpF(28f))
            c.drawRoundRect(pill, context.dpF(14f), context.dpF(14f), labelBg)
            c.drawText(label, pill.left + pad, pill.centerY() - (labelText.descent() + labelText.ascent()) / 2, labelText)
        }
        val ox = (region.left - loc[0]).toFloat()
        val oy = (region.top - loc[1]).toFloat()
        if (bubbles.isNotEmpty()) renderer.draw(c, bubbles.filterIndexed { i, _ -> i != peekIndex }, ox, oy, maxFontPx)
        mark?.let { m ->
            val pad = context.dpF(3f)
            val r = RectF(ox + m.left - pad, oy + m.top - pad, ox + m.right + pad, oy + m.bottom + pad)
            c.drawRoundRect(r, context.dpF(6f), context.dpF(6f), markFill)
            c.drawRoundRect(r, context.dpF(6f), context.dpF(6f), markStroke)
        }
        if (passes.isNotEmpty()) {
            // рамки поверх плашек: каждый вариант картинки — своим цветом
            val order = passes.map { it.variant }.distinct()
            for (p in passes) {
                val i = order.indexOf(p.variant).coerceAtLeast(0)
                boxPaint.color = DebugInfo.passColors[i % DebugInfo.passColors.size]
                val inset = i * context.dpF(1.5f)
                for (l in p.lines) {
                    c.drawRect(ox + l.box.x - inset, oy + l.box.y - inset, ox + l.box.x2 + inset, oy + l.box.y2 + inset, boxPaint)
                }
            }
        }
    }
}
