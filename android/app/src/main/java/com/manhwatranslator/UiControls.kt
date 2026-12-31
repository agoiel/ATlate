package com.manhwatranslator

import android.content.Context
import android.graphics.Color
import android.view.Gravity
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** ScrollView с ограничением высоты (для диалогов). */
class MaxHeightScrollView(ctx: Context, private val maxHeightPx: Int) : ScrollView(ctx) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        super.onMeasure(widthMeasureSpec, MeasureSpec.makeMeasureSpec(maxHeightPx, MeasureSpec.AT_MOST))
    }
}

// ==================================================================== раскрывающийся список

/**
 * Поле выбора, которое по нажатию плавно раскрывается в список вариантов прямо на экране.
 * Варианты разбиты на группы (подзаголовки).
 */
class Dropdown(ctx: Context, label: String, private val items: List<Item>, private val onSelect: (String) -> Unit) :
    LinearLayout(ctx) {

    data class Item(val key: String, val title: String, val subtitle: String, val group: String)

    private val header = LinearLayout(ctx)
    private val titleView = TextView(ctx)
    private val subtitleView = TextView(ctx)
    private val chevron = ImageView(ctx)
    private val list = LinearLayout(ctx)
    private val rows = LinkedHashMap<String, ChoiceItem>()
    private var expanded = false
    private var current = ""

    init {
        val c = T.c
        orientation = VERTICAL
        val r = ctx.dpF(14f)

        header.orientation = HORIZONTAL
        header.gravity = Gravity.CENTER_VERTICAL
        header.isClickable = true
        header.setPadding(ctx.dp(14), ctx.dp(10), ctx.dp(12), ctx.dp(10))
        val col = LinearLayout(ctx).apply { orientation = VERTICAL }
        col.addView(TextView(ctx).apply {
            text = label
            textSize = 11.5f
            typeface = Fonts.medium
            setTextColor(c.text2)
        })
        titleView.textSize = 16f
        titleView.typeface = Fonts.medium
        titleView.setTextColor(c.text)
        col.addView(titleView, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.dp(2) })
        subtitleView.textSize = 12.5f
        subtitleView.setTextColor(c.text2)
        col.addView(subtitleView)
        header.addView(col, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        chevron.setImageDrawable(ctx.tinted(R.drawable.ic_chevron, c.primary))
        header.addView(chevron, LayoutParams(ctx.dp(22), ctx.dp(22)))
        header.setOnClickListener { toggle() }
        addView(header, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))

        list.orientation = VERTICAL
        list.visibility = GONE
        list.setPadding(ctx.dp(8), ctx.dp(2), ctx.dp(8), ctx.dp(10))
        var group = ""
        for (it in items) {
            if (it.group != group) {
                group = it.group
                list.addView(TextView(ctx).apply {
                    text = group
                    textSize = 12f
                    typeface = Fonts.medium
                    setTextColor(c.primary)
                    setPadding(ctx.dp(6), ctx.dp(12), 0, ctx.dp(2))
                })
            }
            val row = ChoiceItem(ctx, it.title, it.subtitle) { choose(it.key) }
            rows[it.key] = row
            list.addView(row, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.dp(6) })
        }
        addView(list, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        render()
        // плавное раскрытие и сворачивание
        layoutTransition = android.animation.LayoutTransition().apply {
            enableTransitionType(android.animation.LayoutTransition.CHANGING)
            setDuration(180)
        }
        background = rounded(c.surfaceAlt, r, ctx.dp(1), c.border)
        header.background = pressable(null, r)
    }

    fun select(key: String) {
        current = key
        render()
    }

    private fun choose(key: String) {
        current = key
        render()
        setExpanded(false)
        onSelect(key)
    }

    private fun toggle() = setExpanded(!expanded)

    private fun setExpanded(on: Boolean) {
        expanded = on
        list.visibility = if (on) VISIBLE else GONE
        chevron.animate().rotation(if (on) 180f else 0f).setDuration(180).start()
        val c = T.c
        background = if (on) rounded(c.surface, context.dpF(14f), context.dp(2), c.primary)
        else rounded(c.surfaceAlt, context.dpF(14f), context.dp(1), c.border)
    }

    private fun render() {
        val item = items.firstOrNull { it.key == current } ?: items.first()
        titleView.text = item.title
        subtitleView.text = item.subtitle
        rows.forEach { (k, v) -> v.setChecked(k == item.key) }
    }
}

// ==================================================================== переключатель из двух-трёх вариантов

/** Сегментированный переключатель для тёмной шапки (например, «Скриншот | Live»). */
class Segmented(ctx: Context, private val options: List<Pair<String, String>>, selected: String,
                private val onSelect: (String) -> Unit) : LinearLayout(ctx) {
    private val views = LinkedHashMap<String, TextView>()
    private var current = selected

    init {
        orientation = HORIZONTAL
        val r = ctx.dpF(22f)
        background = rounded(Color.argb(34, 255, 255, 255), r)
        val pad = ctx.dp(4)
        setPadding(pad, pad, pad, pad)
        for ((key, label) in options) {
            val tv = TextView(ctx).apply {
                text = label
                textSize = 14.5f
                typeface = Fonts.medium
                gravity = Gravity.CENTER
                setPadding(0, ctx.dp(9), 0, ctx.dp(9))
                isClickable = true
                setOnClickListener { select(key, notify = true) }
            }
            views[key] = tv
            addView(tv, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        }
        render()
    }

    fun select(key: String, notify: Boolean = false) {
        if (key == current && !notify) return
        val changed = key != current
        current = key
        render()
        if (notify && changed) onSelect(key)
    }

    private fun render() {
        val r = context.dpF(18f)
        for ((k, v) in views) {
            val on = k == current
            v.background = if (on) rounded(Brand.CREAM, r) else null
            v.setTextColor(if (on) Brand.INK else Brand.CREAM)
        }
    }
}
