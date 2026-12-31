package com.manhwatranslator

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.StateListDrawable
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.Switch
import android.widget.TextView
import kotlin.math.roundToInt

// ==================================================================== фабрика простых элементов

class Ui(val ctx: Context) {
    private val c get() = T.c
    fun dp(v: Int) = ctx.dp(v)

    fun text(t: String, sizeSp: Float, color: Int = c.text, font: Typeface = Fonts.regular): TextView =
        TextView(ctx).apply {
            text = t
            textSize = sizeSp
            setTextColor(color)
            typeface = font
            setLineSpacing(0f, 1.15f)
        }

    fun caption(t: String): TextView = text(t, 13f, c.text2)

    fun icon(res: Int, color: Int, sizeDp: Int = 22): ImageView = ImageView(ctx).apply {
        setImageDrawable(ctx.tinted(res, color))
        layoutParams = LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp))
    }

    fun vertical(): LinearLayout = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }

    fun horizontal(): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
    }

    /** Белая карточка со скруглёнными углами и тонкой рамкой. */
    fun card(): LinearLayout = vertical().apply {
        background = rounded(c.surface, ctx.dpF(20f), dp(1), c.border)
        setPadding(dp(16), dp(16), dp(16), dp(16))
    }

    /** Заголовок карточки: иконка в кружке + название + подпись. */
    fun cardHeader(title: String, iconRes: Int, subtitle: String? = null): LinearLayout = horizontal().apply {
        val badge = FrameLayout(ctx).apply {
            background = rounded(c.selectedBg, ctx.dpF(12f))
            addView(icon(iconRes, c.primary, 20), FrameLayout.LayoutParams(dp(20), dp(20), Gravity.CENTER))
        }
        addView(badge, LinearLayout.LayoutParams(dp(36), dp(36)))
        val col = vertical()
        col.addView(text(title, 16.5f, c.text, Fonts.medium))
        if (subtitle != null) col.addView(text(subtitle, 12.5f, c.text2))
        addView(col, lp(0, weight = 1f).margins(ctx, start = 12))
    }

    fun spacer(hDp: Int): View = View(ctx).apply { layoutParams = lp(h = dp(hDp)) }
}

// ==================================================================== кнопки

enum class PillStyle { PRIMARY, HERO, HERO_OUTLINE, OUTLINE, TONAL }

/** Кнопка-таблетка с иконкой. */
class PillButton(ctx: Context, text: String, iconRes: Int? = null, style: PillStyle = PillStyle.PRIMARY,
                 private val heightDp: Int = 52) : LinearLayout(ctx) {
    private val label = TextView(ctx)
    private val iconView = ImageView(ctx)

    init {
        orientation = HORIZONTAL
        gravity = Gravity.CENTER
        isClickable = true
        isFocusable = true
        minimumHeight = ctx.dp(heightDp)
        setPadding(ctx.dp(18), 0, ctx.dp(18), 0)
        label.textSize = if (heightDp >= 52) 16.5f else 14.5f
        label.typeface = Fonts.medium
        addView(iconView, LayoutParams(ctx.dp(20), ctx.dp(20)).apply { marginEnd = ctx.dp(10) })
        addView(label)
        set(text, iconRes, style)
    }

    fun set(text: String, iconRes: Int?, style: PillStyle) {
        val c = T.c
        val r = context.dpF(heightDp / 2f)
        val (bg, fg) = when (style) {
            PillStyle.PRIMARY -> rounded(c.primary, r) to c.onPrimary
            PillStyle.HERO -> rounded(Brand.CREAM, r) to Brand.INK
            PillStyle.HERO_OUTLINE -> rounded(Color.argb(30, 255, 255, 255), r, context.dp(2), Brand.CREAM) to Brand.CREAM
            PillStyle.OUTLINE -> rounded(Color.TRANSPARENT, r, context.dp(2), c.primary) to c.primary
            PillStyle.TONAL -> rounded(c.selectedBg, r) to c.primary
        }
        val ripple = if (style == PillStyle.PRIMARY || style == PillStyle.HERO_OUTLINE)
            Color.argb(60, 255, 255, 255) else T.c.ripple
        background = pressable(bg, r, ripple)
        label.text = text
        label.setTextColor(fg)
        if (iconRes != null) {
            iconView.setImageDrawable(context.tinted(iconRes, fg))
            iconView.visibility = VISIBLE
        } else {
            iconView.visibility = GONE
        }
    }

    fun onClick(block: () -> Unit) = setOnClickListener { block() }
}

/** Плитка быстрого действия: иконка в кружке и подпись. */
class Tile(ctx: Context, title: String, iconRes: Int, onClick: () -> Unit) : LinearLayout(ctx) {
    init {
        val c = T.c
        orientation = VERTICAL
        gravity = Gravity.CENTER_HORIZONTAL
        isClickable = true
        isFocusable = true
        val r = ctx.dpF(18f)
        background = pressable(rounded(c.surface, r, ctx.dp(1), c.border), r)
        elevation = ctx.dpF(if (c.dark) 0f else 6f)
        setPadding(ctx.dp(8), ctx.dp(14), ctx.dp(8), ctx.dp(12))
        val circle = FrameLayout(ctx).apply {
            background = oval(c.selectedBg)
            addView(ImageView(ctx).apply { setImageDrawable(ctx.tinted(iconRes, c.primary)) },
                FrameLayout.LayoutParams(ctx.dp(22), ctx.dp(22), Gravity.CENTER))
        }
        addView(circle, LayoutParams(ctx.dp(44), ctx.dp(44)))
        addView(TextView(ctx).apply {
            text = title
            textSize = 12.5f
            typeface = Fonts.medium
            setTextColor(c.text)
            gravity = Gravity.CENTER
            maxLines = 2
            setLineSpacing(0f, 1.1f)
        }, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.dp(8) })
        setOnClickListener { onClick() }
    }
}

// ==================================================================== выбор значения

/** Поле выбора: подпись сверху, значение и стрелка вниз. По нажатию — список. */
class PickerView(ctx: Context, label: String, onClick: () -> Unit) : LinearLayout(ctx) {
    private val value = TextView(ctx)

    init {
        val c = T.c
        orientation = VERTICAL
        isClickable = true
        isFocusable = true
        val r = ctx.dpF(14f)
        background = pressable(rounded(c.surfaceAlt, r, ctx.dp(1), c.border), r)
        setPadding(ctx.dp(14), ctx.dp(10), ctx.dp(10), ctx.dp(10))
        addView(TextView(ctx).apply {
            text = label
            textSize = 11.5f
            setTextColor(c.text2)
            typeface = Fonts.medium
        })
        val row = LinearLayout(ctx).apply { orientation = HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        value.textSize = 15f
        value.typeface = Fonts.medium
        value.setTextColor(c.text)
        value.maxLines = 1
        value.ellipsize = android.text.TextUtils.TruncateAt.END
        row.addView(value, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        row.addView(ImageView(ctx).apply { setImageDrawable(ctx.tinted(R.drawable.ic_chevron, c.primary)) },
            LayoutParams(ctx.dp(20), ctx.dp(20)))
        addView(row, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.dp(2) })
        setOnClickListener { onClick() }
    }

    fun setValue(text: String) {
        value.text = text
    }
}

/** Пункт списка с выбором (переводчик): название, описание, галочка. */
class ChoiceItem(ctx: Context, title: String, subtitle: String, onClick: () -> Unit) : LinearLayout(ctx) {
    private val titleView = TextView(ctx)
    private val check = ImageView(ctx)

    init {
        val c = T.c
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        isClickable = true
        isFocusable = true
        setPadding(ctx.dp(14), ctx.dp(11), ctx.dp(12), ctx.dp(11))
        val col = LinearLayout(ctx).apply { orientation = VERTICAL }
        titleView.text = title
        titleView.textSize = 15f
        titleView.typeface = Fonts.medium
        titleView.setTextColor(c.text)
        col.addView(titleView)
        col.addView(TextView(ctx).apply {
            text = subtitle
            textSize = 12.5f
            setTextColor(c.text2)
        })
        addView(col, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        check.setImageDrawable(ctx.tinted(R.drawable.ic_check, c.onPrimary))
        check.background = oval(c.primary)
        check.setPadding(ctx.dp(4), ctx.dp(4), ctx.dp(4), ctx.dp(4))
        addView(check, LayoutParams(ctx.dp(24), ctx.dp(24)))
        setOnClickListener { onClick() }
        setChecked(false)
    }

    fun setChecked(on: Boolean) {
        val c = T.c
        val r = context.dpF(14f)
        background = pressable(
            if (on) rounded(c.selectedBg, r, context.dp(2), c.primary) else rounded(c.surfaceAlt, r, context.dp(1), c.border), r)
        check.visibility = if (on) VISIBLE else INVISIBLE
    }
}

// ==================================================================== ввод

/** Поле ввода с подписью. Рамка подсвечивается, когда поле активно. */
class Field(ctx: Context, label: String, value: String, hint: String = "", secret: Boolean = false,
            multiline: Boolean = false, onChange: (String) -> Unit = {}) : LinearLayout(ctx) {
    val edit = EditText(ctx)

    init {
        val c = T.c
        orientation = VERTICAL
        if (label.isNotEmpty()) {
            addView(TextView(ctx).apply {
                text = label
                textSize = 12.5f
                typeface = Fonts.medium
                setTextColor(c.text2)
            }, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { bottomMargin = ctx.dp(6) })
        }
        val r = ctx.dpF(14f)
        edit.background = StateListDrawable().apply {
            addState(intArrayOf(android.R.attr.state_focused), rounded(c.surface, r, ctx.dp(2), c.primary))
            addState(intArrayOf(), rounded(c.surfaceAlt, r, ctx.dp(1), c.border))
        }
        edit.setPadding(ctx.dp(14), ctx.dp(12), ctx.dp(14), ctx.dp(12))
        edit.setTextColor(c.text)
        edit.setHintTextColor(Color.argb(130, Color.red(c.text2), Color.green(c.text2), Color.blue(c.text2)))
        edit.textSize = 15f
        edit.hint = hint
        edit.setText(value)
        if (multiline) {
            edit.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            edit.gravity = Gravity.TOP or Gravity.START
            edit.minLines = 10
            edit.setHorizontallyScrolling(false)
            edit.setLineSpacing(0f, 1.25f)
        } else {
            edit.setSingleLine(true)
            edit.inputType = if (secret) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            else InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        addView(edit, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        edit.onText(onChange)
    }
}

/** Число с кнопками «−» и «+». */
class Stepper(ctx: Context, title: String, subtitle: String?, initial: Float, private val step: Float,
              private val min: Float, private val max: Float, private val format: (Float) -> String,
              private val onChange: (Float) -> Unit) : LinearLayout(ctx) {
    private val valueView = TextView(ctx)
    var value = initial
        private set

    init {
        val c = T.c
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        val col = LinearLayout(ctx).apply { orientation = VERTICAL }
        col.addView(TextView(ctx).apply { text = title; textSize = 15f; setTextColor(c.text) })
        if (subtitle != null) col.addView(TextView(ctx).apply { text = subtitle; textSize = 12.5f; setTextColor(c.text2) })
        addView(col, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        addView(roundButton(R.drawable.ic_minus) { change(-step) })
        valueView.textSize = 15f
        valueView.typeface = Fonts.medium
        valueView.setTextColor(c.text)
        valueView.gravity = Gravity.CENTER
        addView(valueView, LayoutParams(ctx.dp(56), LayoutParams.WRAP_CONTENT))
        addView(roundButton(R.drawable.ic_plus) { change(step) })
        render()
    }

    private fun roundButton(res: Int, onClick: () -> Unit): View = FrameLayout(context).apply {
        val c = T.c
        background = pressable(oval(c.selectedBg), context.dpF(18f))
        isClickable = true
        addView(ImageView(context).apply { setImageDrawable(context.tinted(res, c.primary)) },
            FrameLayout.LayoutParams(context.dp(18), context.dp(18), Gravity.CENTER))
        layoutParams = LayoutParams(context.dp(36), context.dp(36))
        setOnClickListener { onClick() }
    }

    private fun change(delta: Float) {
        val nv = ((value + delta) * 100).roundToInt() / 100f
        value = nv.coerceIn(min, max)
        render()
        onChange(value)
    }

    private fun render() {
        valueView.text = format(value)
    }
}

/** Строка с переключателем. */
class SwitchRow(ctx: Context, title: String, subtitle: String?, checked: Boolean, onChange: (Boolean) -> Unit) :
    LinearLayout(ctx) {
    private val sw = Switch(ctx)
    private var silent = false

    /** Положение переключателя; изменение отсюда не вызывает onChange (для обновления из кода). */
    var checked: Boolean
        get() = sw.isChecked
        set(v) {
            silent = true
            sw.isChecked = v
            silent = false
        }

    init {
        val c = T.c
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(0, ctx.dp(6), 0, ctx.dp(6))
        val col = LinearLayout(ctx).apply { orientation = VERTICAL }
        col.addView(TextView(ctx).apply { text = title; textSize = 15f; setTextColor(c.text) })
        if (subtitle != null) col.addView(TextView(ctx).apply { text = subtitle; textSize = 12.5f; setTextColor(c.text2) })
        addView(col, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        val states = arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf())
        sw.thumbTintList = ColorStateList(states, intArrayOf(c.primary, if (c.dark) Color.parseColor("#8FB3B9") else Color.WHITE))
        sw.trackTintList = ColorStateList(states, intArrayOf(
            Color.argb(110, Color.red(c.primary), Color.green(c.primary), Color.blue(c.primary)), c.border))
        sw.isChecked = checked
        sw.setOnCheckedChangeListener { _, on -> if (!silent) onChange(on) }
        addView(sw)
        setOnClickListener { sw.toggle() }
    }
}

/** Метка состояния с цветной точкой. */
class StatusChip(ctx: Context) : LinearLayout(ctx) {
    private val dot = View(ctx)
    private val label = TextView(ctx)

    init {
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        background = rounded(Color.argb(38, 255, 255, 255), ctx.dpF(14f))
        setPadding(ctx.dp(10), ctx.dp(5), ctx.dp(12), ctx.dp(5))
        addView(dot, LayoutParams(ctx.dp(8), ctx.dp(8)).apply { marginEnd = ctx.dp(8) })
        label.textSize = 12.5f
        label.typeface = Fonts.medium
        label.setTextColor(Brand.CREAM)
        addView(label)
    }

    fun set(active: Boolean, text: String) {
        dot.background = oval(if (active) Color.parseColor("#9BE7C4") else Color.argb(140, 196, 223, 230))
        label.text = text
    }
}
