package com.manhwatranslator

import android.content.Context
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.graphics.Rect
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.DisplayMetrics
import android.view.WindowManager

/**
 * Захват экрана через MediaProjection.
 *
 * Виртуальный экран работает всю сессию; мы всегда держим последний кадр
 * и превращаем его в картинку только по запросу — так телефон почти не нагружается.
 */
class ScreenCapturer(
    ctx: Context,
    private val projection: MediaProjection,
    private val onStopped: () -> Unit,
) {
    var width: Int
        private set
    var height: Int
        private set
    private val thread = HandlerThread("capture").apply { start() }
    private val handler = Handler(thread.looper)
    private var reader: ImageReader
    private var display: VirtualDisplay? = null
    private val lock = Any()
    private var latest: Image? = null
    @Volatile private var released = false

    private fun screenMetrics(ctx: Context): Triple<Int, Int, Int> {
        val wm = ctx.getSystemService(WindowManager::class.java)
        val w: Int
        val h: Int
        if (Build.VERSION.SDK_INT >= 30) {
            val b = wm.maximumWindowMetrics.bounds
            w = b.width()
            h = b.height()
        } else {
            val m = DisplayMetrics()
            @Suppress("DEPRECATION")
            wm.defaultDisplay.getRealMetrics(m)
            w = m.widthPixels
            h = m.heightPixels
        }
        val density = ctx.resources.displayMetrics.densityDpi
        return Triple(w, h, density)
    }

    private fun newReader(w: Int, h: Int): ImageReader =
        ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 3).apply {
            setOnImageAvailableListener({ r ->
                val img = try { r.acquireLatestImage() } catch (e: IllegalStateException) { null }
                if (img != null) {
                    synchronized(lock) {
                        if (released || r !== reader) {
                            img.close()
                        } else {
                            latest?.close()
                            latest = img
                        }
                    }
                }
            }, handler)
        }

    init {
        val (w, h, density) = screenMetrics(ctx)
        width = w
        height = h
        reader = newReader(width, height)

        // На Android 14+ без колбэка createVirtualDisplay падает
        projection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                release()
                onStopped()
            }
        }, handler)

        display = projection.createVirtualDisplay(
            "ATlate", width, height, density,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, reader.surface, null, handler,
        )
    }

    /** Перестроить захват при повороте экрана или изменении разрешения. */
    fun resize(ctx: Context) {
        if (released) return
        val (nw, nh, density) = screenMetrics(ctx)
        if (nw <= 0 || nh <= 0 || (nw == width && nh == height)) return
        val oldReader: ImageReader = synchronized(lock) {
            if (released) return
            width = nw
            height = nh
            latest?.close()
            latest = null
            val prev = reader
            val fresh = newReader(nw, nh)
            reader = fresh
            try {
                display?.resize(nw, nh, density)
                display?.surface = fresh.surface
            } catch (_: Exception) {}
            prev
        }
        try { oldReader.close() } catch (_: Exception) {}
    }

    /** Последний кадр экрана целиком или null, если кадра ещё нет. */
    fun capture(): Bitmap? = synchronized(lock) {
        val img = latest ?: return null
        val plane = img.planes[0]
        val pixelStride = plane.pixelStride
        val rowStride = plane.rowStride
        val buffer = plane.buffer
        buffer.rewind()
        val padded = Bitmap.createBitmap(rowStride / pixelStride, img.height, Bitmap.Config.ARGB_8888)
        padded.copyPixelsFromBuffer(buffer)
        if (padded.width == img.width) return padded
        val out = Bitmap.createBitmap(padded, 0, 0, img.width, img.height)
        padded.recycle()
        out
    }

    /**
     * Уменьшенная серая копия участка экрана — по ней Live следит, движется ли страница.
     *
     * Точки читаются прямо из последнего кадра. Раньше ради этого каждые 0,7 с создавалась
     * картинка всего экрана (около 10 МБ на обычном телефоне), потом её вырезка и уменьшенная
     * копия — и всё это в главном потоке.
     */
    fun sampleGray(r: Rect, w: Int): IntArray? = synchronized(lock) {
        val img = latest ?: return null
        val rr = Rect(r)
        if (!rr.intersect(0, 0, img.width, img.height) || rr.width() < 10 || rr.height() < 10) return null
        val h = maxOf(1, w * rr.height() / rr.width())
        val plane = img.planes[0]
        val buf = plane.buffer
        val rowStride = plane.rowStride
        val pixelStride = plane.pixelStride
        val limit = buf.limit()
        val cellW = rr.width().toFloat() / w
        val cellH = rr.height().toFloat() / h
        val out = IntArray(w * h)
        for (j in 0 until h) for (i in 0 until w) {
            // четыре точки на клетку: одна точка слишком «шумит» на мелком тексте
            var sum = 0
            var n = 0
            for (dy in 0..1) for (dx in 0..1) {
                val x = (rr.left + (i + 0.25f + 0.5f * dx) * cellW).toInt().coerceIn(rr.left, rr.right - 1)
                val y = (rr.top + (j + 0.25f + 0.5f * dy) * cellH).toInt().coerceIn(rr.top, rr.bottom - 1)
                val p = y * rowStride + x * pixelStride
                if (p + 2 < limit) {
                    // RGBA: три байта цвета подряд
                    sum += (buf.get(p).toInt() and 0xFF) + (buf.get(p + 1).toInt() and 0xFF) +
                        (buf.get(p + 2).toInt() and 0xFF)
                    n++
                }
            }
            out[j * w + i] = if (n > 0) sum / (3 * n) else 0
        }
        out
    }

    fun release() {
        if (released) return
        released = true
        try { display?.release() } catch (_: Exception) {}
        display = null
        synchronized(lock) {
            latest?.close()
            latest = null
        }
        try { reader.close() } catch (_: Exception) {}
        thread.quitSafely()
    }

    fun stop() {
        release()
        try { projection.stop() } catch (_: Exception) {}
    }
}
