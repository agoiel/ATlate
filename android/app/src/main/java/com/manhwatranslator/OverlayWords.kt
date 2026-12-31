package com.manhwatranslator

import android.content.Context
import android.graphics.Rect
import android.graphics.RectF
import android.os.Handler
import android.view.View
import android.view.WindowManager
import com.manhwatranslator.core.Bubble
import com.manhwatranslator.core.Settings
import com.manhwatranslator.core.TitleStore
import com.manhwatranslator.core.Vocabulary
import com.manhwatranslator.core.Word
import com.manhwatranslator.core.trf
import com.manhwatranslator.core.wordsOf

/**
 * «Слова на экране» для [OverlayService]: невидимые окна касаний над плашками перевода
 * и всплывающие кнопки «Копировать» / «В словарик» над выбранным словом.
 */
internal class OverlayWords(
    private val ctx: Context,
    private val wm: WindowManager,
    private val settings: Settings,
    private val main: Handler,
    private val overlayParams: (w: Int, h: Int, extraFlags: Int) -> WindowManager.LayoutParams,
    private val getTranslationView: () -> TranslationView?,
    private val getButton: () -> Pair<FloatingButton?, WindowManager.LayoutParams?>,
    private val isRunning: () -> Boolean,
    private val runWorker: (() -> Unit) -> Boolean,
    private val onSwipeClear: () -> Unit,
) {
    private val touchViews = ArrayList<View>()
    private var chips: WordChipsView? = null
    private var picked: Triple<Int, Bubble, Word>? = null   // номер облака, облако, слово
    private var pickedRegion = Rect()
    private val dismissChips = Runnable { closeWordChips() }

    /** Окна касаний ровно над плашками: удержание пальца на слове — «Копировать» и «В словарик». */
    fun addWordTouch(region: Rect) {
        removeWordTouch()
        val tv = getTranslationView() ?: return
        if (!settings.wordTouch || !tv.hasContent) return
        for ((index, r) in tv.plateRects()) {
            val v = WordTouchView(ctx,
                onLongPress = { x, y -> pickWord(index, x, y, region) },
                onTap = { x, y -> if (picked?.first == index) pickWord(index, x, y, region) else closeWordChips() },
                onSwipe = {
                    // палец повели по плашке — листают главу: убираем перевод, следующий жест уже листает
                    closeWordChips()
                    onSwipeClear()
                })
            val p = overlayParams(r.width().toInt().coerceAtLeast(1), r.height().toInt().coerceAtLeast(1), 0)
            p.x = r.left.toInt()
            p.y = r.top.toInt()
            try {
                wm.addView(v, p)
                touchViews.add(v)
            } catch (_: Exception) {
            }
        }
        // кнопка стоит над плашкой — поднимаем её поверх окон касаний, иначе её не нажать
        val (b, bp) = getButton()
        if (b != null && bp != null) {
            val br = RectF(bp.x.toFloat(), bp.y.toFloat(), (bp.x + b.sizePx).toFloat(), (bp.y + b.sizePx).toFloat())
            if (tv.plateRects().any { RectF.intersects(it.second, br) }) {
                try { wm.removeView(b); wm.addView(b, bp) } catch (_: Exception) {}
            }
        }
    }

    fun removeWordTouch() {
        closeWordChips()
        for (v in touchViews) try { wm.removeView(v) } catch (_: Exception) {}
        touchViews.clear()
    }

    fun closeWordChips() {
        main.removeCallbacks(dismissChips)
        chips?.let { try { wm.removeView(it) } catch (_: Exception) {} }
        chips = null
        picked = null
        getTranslationView()?.unpeek()
    }

    /** Слово оригинала под пальцем (координаты экрана) в облаке. */
    private fun wordAt(bubble: Bubble, x: Float, y: Float, region: Rect): Word? {
        val ix = x - region.left
        val iy = y - region.top
        val words = bubble.lines.flatMap { wordsOf(it) }.filter { Vocabulary.clean(it.text).isNotEmpty() }
        if (words.isEmpty()) return null
        // точное попадание, иначе — ближайшее слово облака (палец толще слова)
        words.firstOrNull { w -> ix >= w.box.x - 4 && ix <= w.box.x2 + 4 && iy >= w.box.y - 4 && iy <= w.box.y2 + 4 }?.let { return it }
        return words.minByOrNull { w ->
            val dx = maxOf(w.box.x - ix, 0f, ix - w.box.x2)
            val dy = maxOf(w.box.y - iy, 0f, iy - w.box.y2)
            dx * dx + dy * dy
        }
    }

    private fun pickWord(index: Int, x: Float, y: Float, region: Rect) {
        val tv = getTranslationView() ?: return
        val bubble = tv.shownBubbles.getOrNull(index) ?: return
        val word = wordAt(bubble, x, y, region) ?: return
        main.removeCallbacks(dismissChips)
        picked = Triple(index, bubble, word)
        pickedRegion = Rect(region)
        tv.peek(index, RectF(word.box.x, word.box.y, word.box.x2, word.box.y2))
        showWordChips(region, word)
    }

    private fun showWordChips(region: Rect, word: Word) {
        chips?.let { try { wm.removeView(it) } catch (_: Exception) {} }
        val v = WordChipsView(ctx, onCopy = { copyWord() }, onAdd = { addWord() },
            // касание мимо кнопок: чуть позже закрыть — если коснулись другого слова, оно откроется снова
            onOutside = { main.postDelayed(dismissChips, 150) })
        val p = overlayParams(WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH)
        v.measure(View.MeasureSpec.UNSPECIFIED, View.MeasureSpec.UNSPECIFIED)
        val screenW = ctx.resources.displayMetrics.widthPixels
        val gap = ctx.dpF(6f).toInt()
        val cx = region.left + word.box.cx
        p.x = (cx - v.measuredWidth / 2f).toInt().coerceIn(gap, (screenW - v.measuredWidth - gap).coerceAtLeast(gap))
        val above = (region.top + word.box.y - v.measuredHeight - gap).toInt()
        p.y = if (above > gap) above else (region.top + word.box.y2 + gap).toInt()
        try {
            wm.addView(v, p)
            chips = v
        } catch (_: Exception) {
        }
    }

    private fun copyWord() {
        val w = picked?.third ?: return
        val word = Vocabulary.clean(w.text)
        copyToClipboard(ctx, word, trf("Скопировано: %s", word))
        chips?.say(trf("Скопировано: %s", word))
        main.postDelayed(dismissChips, 1200)
    }

    private fun addWord() {
        val (_, bubble, w) = picked ?: return
        val lang = bubble.lang.ifBlank { settings.sourceLang }
        val word = Vocabulary.baseForm(w.text, lang)
        val old = Vocabulary.find(Vocabulary.load(ctx), word, lang)
        if (old != null && old.translation.isNotBlank()) {
            chips?.say(trf("Уже в словарике: %s — %s", old.word, old.translation))
            main.postDelayed(dismissChips, 2500)
            return
        }
        chips?.say(trf("Перевожу «%s»…", word))
        val shown = chips
        val title = TitleStore.load(ctx, settings.activeTitle)?.name ?: ""
        val entry = Vocabulary.Entry(word, lang = lang, tgt = settings.targetLang, context = bubble.text,
            contextTr = bubble.translation, title = title)
        runWorker {
            val failed = try {
                entry.translation = Vocabulary.translateWord(ctx, settings, word, lang, entry.context, entry.contextTr).first
                ""
            } catch (e: Exception) {
                e.message.orEmpty()
            }
            val (saved, _) = try { Vocabulary.add(ctx, entry) } catch (_: Exception) { entry to false }
            main.post {
                if (isRunning() && chips === shown && shown != null) {
                    shown.say(if (failed.isEmpty()) trf("%s — %s · в словарике", saved.word, saved.translation.ifBlank { "?" })
                    else trf("%s — в словарике, перевод не получен", saved.word))
                    main.postDelayed(dismissChips, 2500)
                }
            }
        }
    }
}
