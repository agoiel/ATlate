package com.manhwatranslator

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.view.MotionEvent
import android.view.View
import com.manhwatranslator.core.tr

// ==================================================================== панель режима разработчика

/**
 * Небольшая панель с отладочной информацией (только в режиме разработчика).
 * Свёрнута — одна строка с общим временем; нажатие разворачивает подробности.
 */
@SuppressLint("ViewConstructor")
class DebugPanel(ctx: Context, private val onCopy: (String) -> Unit, private val onClose: () -> Unit) :
    android.widget.LinearLayout(ctx) {
    private val body = android.widget.TextView(ctx).apply {
        textSize = 12f
        typeface = Typeface.MONOSPACE
        setTextColor(Brand.CREAM)
        setLineSpacing(0f, 1.1f)
    }
    private var full = ""
    private var expanded = false

    init {
        orientation = VERTICAL
        background = android.graphics.drawable.GradientDrawable().apply {
            cornerRadius = ctx.dpF(14f)
            setColor(Color.argb(235, 0x3D, 0x2B, 0x28))
            setStroke(ctx.dpF(1f).toInt(), Brand.SAND)
        }
        val pad = ctx.dpF(10f).toInt()
        setPadding(pad, pad, pad, ctx.dpF(4f).toInt())
        addView(body)
        body.setOnClickListener { expanded = !expanded; render() }
        val row = android.widget.LinearLayout(ctx).apply { gravity = android.view.Gravity.END }
        fun action(title: String, block: () -> Unit) = android.widget.TextView(ctx).apply {
            text = title
            textSize = 13f
            typeface = Fonts.medium
            setTextColor(Brand.SAND)
            val h = ctx.dpF(10f).toInt()
            val v = ctx.dpF(6f).toInt()
            setPadding(h, v, h, v)
            setOnClickListener { block() }
        }
        row.addView(action(tr("Подробнее")) { expanded = !expanded; render() })
        row.addView(action(tr("Копировать")) { onCopy(full) })
        row.addView(action(tr("Скрыть")) { onClose() })
        addView(row)
    }

    fun set(text: String) {
        full = text
        render()
    }

    private fun render() {
        body.text = if (expanded) full else full.lineSequence().take(2).joinToString("\n")
    }
}

// ==================================================================== слова на экране

/**
 * Невидимое окно над плашкой перевода: удержание пальца выбирает слово оригинала, касание —
 * другое слово того же облака, проведение пальцем — убирает перевод, чтобы листать дальше.
 * Окно слоя с переводом касания пропускает (иначе нельзя было бы листать главу), поэтому
 * касания ловят только такие окна — ровно над плашками.
 */
@SuppressLint("ViewConstructor", "ClickableViewAccessibility")
class WordTouchView(
    ctx: Context,
    private val onLongPress: (Float, Float) -> Unit,
    private val onTap: (Float, Float) -> Unit,
    private val onSwipe: () -> Unit,
) : View(ctx) {
    private val detector = android.view.GestureDetector(ctx, object : android.view.GestureDetector.SimpleOnGestureListener() {
        override fun onDown(e: MotionEvent) = true
        override fun onLongPress(e: MotionEvent) = this@WordTouchView.onLongPress(e.rawX, e.rawY)
        override fun onSingleTapUp(e: MotionEvent): Boolean { onTap(e.rawX, e.rawY); return true }
        override fun onScroll(e1: MotionEvent?, e2: MotionEvent, dx: Float, dy: Float): Boolean {
            if (!swiped) { swiped = true; onSwipe() }
            return true
        }
    })
    private var swiped = false

    override fun onTouchEvent(e: MotionEvent): Boolean {
        if (e.actionMasked == MotionEvent.ACTION_DOWN) swiped = false
        return detector.onTouchEvent(e)
    }
}

/** Две кнопки над словом: «Копировать» и «В словарик»; потом — короткий итог вместо них.
 *  Общей подложки нет: у каждой кнопки свой фон, между ними — прозрачный промежуток. */
@SuppressLint("ViewConstructor")
class WordChipsView(ctx: Context, onCopy: () -> Unit, onAdd: () -> Unit, private val onOutside: () -> Unit) :
    android.widget.LinearLayout(ctx) {
    private val copy = chip(ctx, tr("Копировать"), onCopy)
    private val add = chip(ctx, tr("В словарик"), onAdd)
    private val msg = android.widget.TextView(ctx).apply {
        textSize = 14f
        typeface = Fonts.medium
        setTextColor(Brand.CREAM)
        val h = ctx.dpF(14f).toInt()
        val v = ctx.dpF(9f).toInt()
        setPadding(h, v, h, v)
        background = chipBackground(ctx)
        visibility = GONE
    }

    init {
        orientation = HORIZONTAL
        val gap = ctx.dpF(6f).toInt()
        addView(copy)
        addView(add, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT).apply { marginStart = gap })
        addView(msg)
    }

    private fun chip(ctx: Context, title: String, action: () -> Unit) = android.widget.TextView(ctx).apply {
        text = title
        textSize = 14.5f
        typeface = Fonts.medium
        setTextColor(Brand.CREAM)
        val h = ctx.dpF(14f).toInt()
        val v = ctx.dpF(9f).toInt()
        setPadding(h, v, h, v)
        background = android.graphics.drawable.RippleDrawable(
            android.content.res.ColorStateList.valueOf(Color.argb(70, 243, 227, 204)), chipBackground(ctx), null)
        setOnClickListener { action() }
    }

    /** Фон одной кнопки: тёмная таблетка с тонкой светлой обводкой — читается и на тёмной странице. */
    private fun chipBackground(ctx: Context) = android.graphics.drawable.GradientDrawable().apply {
        cornerRadius = ctx.dpF(18f)
        setColor(Color.rgb(63, 45, 39))
        setStroke(ctx.dpF(1f).toInt(), Color.rgb(107, 80, 69))
    }

    /** Вместо кнопок — короткий итог («Скопировано», «hunter — охотник · в словарике»). */
    fun say(text: String) {
        copy.visibility = GONE
        add.visibility = GONE
        msg.text = text
        msg.visibility = VISIBLE
    }

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(e: MotionEvent): Boolean {
        if (e.actionMasked == MotionEvent.ACTION_OUTSIDE) {
            onOutside()
            return true
        }
        return super.onTouchEvent(e)
    }
}
