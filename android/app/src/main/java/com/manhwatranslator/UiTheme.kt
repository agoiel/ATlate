package com.manhwatranslator

import android.app.Activity
import android.content.Context
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.text.Editable
import android.text.TextWatcher
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import kotlin.math.roundToInt

// ==================================================================== палитра

/** Цвета бренда — взяты с иконки приложения. */
object Brand {
    val INK = Color.parseColor("#3D2B28")     // тёмные волосы
    val COCOA = Color.parseColor("#6B4A33")   // тёплый коричневый
    val SAND = Color.parseColor("#AC8653")    // фон иконки
    val CREAM = Color.parseColor("#F3E3CC")   // кожа и страницы книги
    val BOW = Color.parseColor("#8D2A32")     // бант
}

/** Цвета интерфейса для светлой и тёмной темы, собранные из палитры бренда. */
class Palette(val dark: Boolean) {
    val bg = if (dark) Color.parseColor("#211816") else Color.parseColor("#F7EFE4")
    val surface = if (dark) Color.parseColor("#33241F") else Color.WHITE
    val surfaceAlt = if (dark) Color.parseColor("#3F2D27") else Color.parseColor("#FBF6EF")
    val border = if (dark) Color.parseColor("#574036") else Color.parseColor("#EBDCC8")
    val text = if (dark) Color.parseColor("#F5E9DA") else Brand.INK
    val text2 = if (dark) Color.parseColor("#C9B29A") else Color.parseColor("#7C6455")
    val primary = if (dark) Color.parseColor("#D9B27C") else Brand.COCOA
    val onPrimary = if (dark) Brand.INK else Color.WHITE
    val selectedBg = if (dark) Color.parseColor("#574036") else Brand.CREAM
    val heroStart = Brand.INK
    val heroEnd = Color.parseColor("#7A5638")
    val ripple = if (dark) Color.argb(50, 243, 227, 204) else Color.argb(40, 107, 74, 51)
}

object T {
    var c = Palette(false)
        private set

    fun init(ctx: Context) {
        val night = ctx.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
        c = Palette(night == Configuration.UI_MODE_NIGHT_YES)
    }
}

object Fonts {
    val regular: Typeface = Typeface.create("sans-serif", Typeface.NORMAL)
    val medium: Typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    val bold: Typeface = Typeface.create("sans-serif", Typeface.BOLD)
    val mono: Typeface = Typeface.MONOSPACE
}

// ==================================================================== утилиты

fun Context.dp(v: Int): Int = (v * resources.displayMetrics.density).roundToInt()
fun Context.dpF(v: Float): Float = v * resources.displayMetrics.density

fun rounded(color: Int, radius: Float, strokeWidth: Int = 0, strokeColor: Int = 0): GradientDrawable =
    GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        cornerRadius = radius
        setColor(color)
        if (strokeWidth > 0) setStroke(strokeWidth, strokeColor)
    }

fun oval(color: Int): GradientDrawable = GradientDrawable().apply {
    shape = GradientDrawable.OVAL
    setColor(color)
}

/** Фон с эффектом нажатия. */
fun pressable(content: Drawable?, radius: Float, rippleColor: Int = T.c.ripple): Drawable =
    RippleDrawable(ColorStateList.valueOf(rippleColor), content, rounded(Color.WHITE, radius))

fun Context.tinted(res: Int, color: Int): Drawable = getDrawable(res)!!.mutate().apply { setTint(color) }

fun lp(w: Int = ViewGroup.LayoutParams.MATCH_PARENT, h: Int = ViewGroup.LayoutParams.WRAP_CONTENT,
       weight: Float = 0f): LinearLayout.LayoutParams = LinearLayout.LayoutParams(w, h, weight)

fun LinearLayout.LayoutParams.margins(ctx: Context, start: Int = 0, top: Int = 0, end: Int = 0, bottom: Int = 0) =
    apply { setMargins(ctx.dp(start), ctx.dp(top), ctx.dp(end), ctx.dp(bottom)) }

fun EditText.onText(block: (String) -> Unit) = addTextChangedListener(object : TextWatcher {
    override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
    override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
    override fun afterTextChanged(s: Editable?) = block(s?.toString() ?: "")
})

/** Отступы под системные панели (приложение рисуется от края до края). */
fun View.onSystemBars(block: (top: Int, bottom: Int) -> Unit) {
    setOnApplyWindowInsetsListener { _, insets ->
        val (top, bottom) = if (Build.VERSION.SDK_INT >= 30) {
            val i = insets.getInsets(WindowInsets.Type.systemBars())
            i.top to i.bottom
        } else {
            legacyInsets(insets)
        }
        block(top, bottom)
        insets
    }
    requestApplyInsets()
}

@Suppress("DEPRECATION")
private fun legacyInsets(i: WindowInsets): Pair<Int, Int> = i.systemWindowInsetTop to i.systemWindowInsetBottom

/** Окно от края до края: шапка уходит под строку состояния. */
@Suppress("DEPRECATION")
fun Activity.setupEdgeToEdge() {
    val lightNav = !T.c.dark
    window.statusBarColor = Color.TRANSPARENT
    window.navigationBarColor = Color.TRANSPARENT
    if (Build.VERSION.SDK_INT >= 30) {
        window.setDecorFitsSystemWindows(false)
        window.insetsController?.setSystemBarsAppearance(
            if (lightNav) WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS else 0,
            WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS or WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS,
        )
    } else {
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
            View.SYSTEM_UI_FLAG_LAYOUT_STABLE or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or
            (if (lightNav) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)
    }
}

// ==================================================================== фон шапки

/** Градиент из палитры, скруглённый низ и полупрозрачные облачка для настроения. */
class HeroDrawable(private val ctx: Context, private val radius: Float) : Drawable() {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val deco = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE }
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }
    private val clip = Path()
    private val bubble = Path()

    override fun draw(canvas: Canvas) {
        val b = bounds
        if (b.isEmpty) return
        val w = b.width().toFloat()
        val h = b.height().toFloat()
        paint.shader = LinearGradient(b.left.toFloat(), b.top.toFloat(), b.right.toFloat(), b.bottom.toFloat(),
            T.c.heroStart, T.c.heroEnd, Shader.TileMode.CLAMP)
        clip.reset()
        clip.addRoundRect(RectF(b), floatArrayOf(0f, 0f, 0f, 0f, radius, radius, radius, radius), Path.Direction.CW)
        canvas.save()
        canvas.clipPath(clip)
        canvas.drawRect(b, paint)

        // большие мягкие круги
        deco.alpha = 16
        canvas.drawCircle(b.left + w * 0.92f, b.top + h * 0.18f, w * 0.30f, deco)
        deco.alpha = 10
        canvas.drawCircle(b.left + w * 1.02f, b.top + h * 0.95f, w * 0.26f, deco)

        // контур облачка с хвостиком и строками текста
        val bw = w * 0.30f
        val bh = bw * 0.62f
        val left = b.left + w * 0.66f
        val top = b.top + h * 0.10f
        bubble.reset()
        bubble.addOval(RectF(left, top, left + bw, top + bh), Path.Direction.CW)
        line.alpha = 46
        line.strokeWidth = ctx.dpF(2f)
        canvas.drawPath(bubble, line)
        val tail = Path().apply {
            moveTo(left + bw * 0.28f, top + bh * 0.92f)
            lineTo(left + bw * 0.18f, top + bh * 1.22f)
            lineTo(left + bw * 0.42f, top + bh * 0.98f)
        }
        canvas.drawPath(tail, line)
        line.strokeWidth = ctx.dpF(3f)
        line.alpha = 40
        val cx = left + bw / 2
        canvas.drawLine(cx - bw * 0.24f, top + bh * 0.38f, cx + bw * 0.24f, top + bh * 0.38f, line)
        canvas.drawLine(cx - bw * 0.30f, top + bh * 0.54f, cx + bw * 0.30f, top + bh * 0.54f, line)
        canvas.drawLine(cx - bw * 0.16f, top + bh * 0.70f, cx + bw * 0.16f, top + bh * 0.70f, line)
        canvas.restore()
    }

    override fun setAlpha(alpha: Int) {}
    override fun setColorFilter(colorFilter: ColorFilter?) {}

    @Deprecated("Deprecated in Java")
    override fun getOpacity(): Int = PixelFormat.TRANSLUCENT
}

/** Скопировать текст в буфер обмена. На Android 13+ система сама показывает, что скопировано. */
fun copyToClipboard(ctx: Context, text: String, done: String) {
    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
    cm.setPrimaryClip(android.content.ClipData.newPlainText("ATlate", text))
    if (Build.VERSION.SDK_INT < 33) Toast.makeText(ctx, done, Toast.LENGTH_SHORT).show()
}
