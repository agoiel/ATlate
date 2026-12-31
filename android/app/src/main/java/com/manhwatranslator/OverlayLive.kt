package com.manhwatranslator

import android.graphics.Rect
import android.os.Handler
import kotlin.math.abs

/**
 * Контроллер режима Live для [OverlayService]: периодически сравнивает уменьшенные кадры зоны
 * и запускает перевод, как только прокрутка остановилась, а при сдвиге убирает старый перевод.
 */
internal class OverlayLive(
    private val main: Handler,
    private val canStep: () -> Boolean,
    private val sampleGray: (Rect, Int) -> IntArray?,
    private val getRegion: () -> Rect?,
    private val onClearForMove: () -> Unit,
    private val onTriggerTranslate: () -> Unit,
    private val onStateChanged: () -> Unit,
) {
    companion object {
        private const val LIVE_INTERVAL_MS = 700L
    }

    var isOn = false
        private set
    private var shown = false               // перевод показан и страница не двигалась
    private var prevThumb: IntArray? = null // предыдущий кадр (уменьшенный)
    private var baseThumb: IntArray? = null // кадр сразу после показа перевода

    private val tick = object : Runnable {
        override fun run() {
            step()
            if (isOn) main.postDelayed(this, LIVE_INTERVAL_MS)
        }
    }

    fun setEnabled(on: Boolean) {
        isOn = on
        main.removeCallbacks(tick)
        resetFrameState()
        if (on) main.postDelayed(tick, 300)
        onStateChanged()
    }

    fun stopSilent() {
        isOn = false
        main.removeCallbacks(tick)
    }

    fun resetFrameState() {
        shown = false
        prevThumb = null
        baseThumb = null
    }

    fun onResultShown() {
        if (isOn) {
            // запоминаем кадр уже с переводом: дальше следим, не сдвинулась ли страница
            shown = true
            baseThumb = null
        }
    }

    private fun diff(a: IntArray, b: IntArray): Float {
        if (a.size != b.size) return 255f
        var sum = 0L
        for (i in a.indices) sum += abs(a[i] - b[i])
        return sum.toFloat() / a.size
    }

    /**
     * Шаг Live: пока страница двигается — перевода нет; как только два кадра подряд совпали —
     * переводим. Перевод держится, пока картинка не изменится (пользователь листает дальше).
     */
    private fun step() {
        if (!isOn || !canStep()) return
        val region = getRegion() ?: return
        // уменьшенная копия зоны читается прямо из кадра — без картинки всего экрана
        val cur = sampleGray(region, 48) ?: return
        if (shown) {
            val base = baseThumb
            if (base == null) {
                baseThumb = cur
            } else if (diff(base, cur) > 6f) {
                // страница сдвинулась — убираем старый перевод и ждём остановки
                shown = false
                baseThumb = null
                prevThumb = cur
                onClearForMove()
            }
            return
        }
        val prev = prevThumb
        prevThumb = cur
        if (prev != null && diff(prev, cur) < 2.5f) {
            onTriggerTranslate()
        }
    }
}
