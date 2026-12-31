package com.manhwatranslator

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.drawable.GradientDrawable
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.manhwatranslator.core.GlossaryStore
import com.manhwatranslator.core.History
import com.manhwatranslator.core.I18n
import com.manhwatranslator.core.Languages
import com.manhwatranslator.core.Ocr
import com.manhwatranslator.core.PageResult
import com.manhwatranslator.core.Pipeline
import com.manhwatranslator.core.Settings
import com.manhwatranslator.core.TitleStore
import com.manhwatranslator.core.Updates
import com.manhwatranslator.core.tr
import com.manhwatranslator.core.trf
import kotlin.concurrent.thread

class MainActivity : Activity() {

    companion object {
        /** Открыть словарик сразу (из меню плавающей кнопки) */
        const val EXTRA_VOCABULARY = "vocabulary"
        /** Куда писать об ошибках и идеях (карточка «Обратная связь») */
        const val FEEDBACK_EMAIL = "arcgobabuiss@gmail.com"
        private const val REQ_CAPTURE = 1
        private const val REQ_PICK = 2
        private const val REQ_NOTIF = 3
        private const val REQ_SYNC_EXPORT = 4
        private const val REQ_SYNC_IMPORT = 5
    }

    private lateinit var s: Settings
    private lateinit var ui: Ui
    private val main = Handler(Looper.getMainLooper())
    private var testPipeline: Pipeline? = null

    private lateinit var heroInner: LinearLayout
    private lateinit var statusChip: StatusChip
    private lateinit var startBtn: PillButton
    private lateinit var modeSwitch: Segmented
    private lateinit var modeHint: TextView
    private lateinit var srcPicker: PickerView
    private lateinit var tgtPicker: PickerView
    /** Место для плашки «вышла новая версия» (пустое, пока её нет). */
    private lateinit var updateSlot: LinearLayout
    private lateinit var titlesUi: MainTitles
    private lateinit var syncUi: MainSync
    private lateinit var settingsUi: MainSettings
    private var lastRunning: Boolean? = null

    private val poll = object : Runnable {
        override fun run() {
            updateRunning()
            main.postDelayed(this, 1000)
        }
    }

    // ================================================================ экран
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        T.init(this)
        I18n.init(this)
        s = Settings(this)
        GlossaryStore.installBundled(this, s)
        ui = Ui(this)
        syncUi = MainSync(
            activity = this,
            ui = ui,
            main = main,
            reqExport = REQ_SYNC_EXPORT,
            reqImport = REQ_SYNC_IMPORT,
            onSynced = { titlesUi.refresh(); notifyContextChanged() },
            onToast = ::toast,
        )
        titlesUi = MainTitles(
            activity = this,
            s = s,
            ui = ui,
            onContextChanged = ::notifyContextChanged,
            onResetSession = ::resetSession,
            onOpenSync = { syncUi.openMenu() },
            onToast = ::toast,
        )
        settingsUi = MainSettings(
            activity = this,
            s = s,
            ui = ui,
            onRefreshAutoGlossary = { titlesUi.refreshAutoGlossary() },
            onCheckUpdates = ::checkUpdates,
            onShowUpdate = ::showUpdate,
            onToast = ::toast,
        )

        val root = ui.vertical()
        root.addView(buildHero())
        root.addView(buildTiles(), lp().margins(this, 16, -34, 16, 0))
        val content = ui.vertical()
        updateSlot = ui.vertical().apply { visibility = View.GONE }
        content.addView(updateSlot)
        content.addView(buildLanguages(), lp().margins(this, top = 16))
        content.addView(settingsUi.buildTranslatorCard(), lp().margins(this, top = 14))
        content.addView(titlesUi.buildCard(), lp().margins(this, top = 14))
        content.addView(settingsUi.buildTuningCard(), lp().margins(this, top = 14))
        content.addView(settingsUi.buildDeveloperCard(), lp().margins(this, top = 14))
        content.addView(settingsUi.buildFeedbackCard(), lp().margins(this, top = 14))
        content.addView(ui.caption(trf("ATlate %s · распознавание: Google ML Kit", BuildConfig.VERSION_NAME)).apply {
            gravity = Gravity.CENTER
            alpha = 0.8f
        }, lp().margins(this, top = 22))
        root.addView(content, lp().margins(this, 16, 0, 16, 0))

        val scroll = ScrollView(this).apply {
            isFillViewport = true
            isVerticalScrollBarEnabled = false
            setBackgroundColor(T.c.bg)
            addView(root)
        }
        setContentView(scroll)
        setupEdgeToEdge()
        scroll.onSystemBars { top, bottom ->
            heroInner.setPadding(dp(20), top + dp(18), dp(20), dp(56))
            root.setPadding(0, 0, 0, bottom + dp(24))
        }
        handleShare(intent)
        openVocabularyIfAsked(intent)
        showUpdate()
        checkUpdates()
    }

    // ---------------------------------------------------------------- обновления
    /** Раз в день спросить у GitHub, не вышла ли новая версия (в фоне). */
    private fun checkUpdates(force: Boolean = false) {
        if (!force && !Updates.due(s)) return
        thread(isDaemon = true, name = "update-check") {
            val r = Updates.fetch() ?: return@thread      // не удалось — попробуем при следующем запуске
            runOnUiThread {
                if (isDestroyed) return@runOnUiThread
                s.updateCheckedAt = System.currentTimeMillis()
                s.updateLatest = r.version
                s.updateUrl = r.url
                showUpdate()
            }
        }
    }

    /** Плашка «вышла новая версия» — только когда она действительно вышла. */
    private fun showUpdate() {
        updateSlot.removeAllViews()
        val r = if (s.updateCheck) Updates.offer(s, BuildConfig.VERSION_NAME) else null
        if (r == null) {
            updateSlot.visibility = View.GONE
            return
        }
        val card = ui.card()
        card.addView(ui.cardHeader(trf("Вышла версия %s", r.version), R.drawable.ic_download,
            trf("Сейчас у вас %s. Скачайте ATlate.apk и откройте его — приложение обновится, настройки сохранятся.",
                BuildConfig.VERSION_NAME)))
        val row = ui.horizontal()
        val later = PillButton(this, tr("Позже"), null, PillStyle.OUTLINE, 44)
        later.onClick {
            s.updateSkip = r.version
            showUpdate()
        }
        val get = PillButton(this, tr("Скачать"), R.drawable.ic_download, PillStyle.PRIMARY, 44)
        get.onClick {
            try {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(r.url)))
            } catch (_: Exception) {
                toast(r.url)
            }
        }
        row.addView(later, lp(0, weight = 1f))
        row.addView(get, lp(0, weight = 1f).margins(this, start = 10))
        card.addView(row, lp().margins(this, top = 12))
        updateSlot.addView(card, lp().margins(this, top = 16))
        updateSlot.visibility = View.VISIBLE
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleShare(intent)
        openVocabularyIfAsked(intent)
    }

    private fun openVocabularyIfAsked(intent: Intent?) {
        if (intent?.getBooleanExtra(EXTRA_VOCABULARY, false) == true) {
            intent.removeExtra(EXTRA_VOCABULARY)
            Dialogs.vocabulary(this)
        }
    }

    override fun onResume() {
        super.onResume()
        if (s.autoLang) Ocr.requestAllModules(this) else Ocr.requestModules(this, Languages.src(s.sourceLang))
        titlesUi.refresh()
        renderLanguages()       // язык мог смениться автоопределением, пока окно было свёрнуто
        main.post(poll)
    }

    override fun onPause() {
        main.removeCallbacks(poll)
        super.onPause()
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        shot?.recycle()
        shot = null
        testPipeline?.close()
        super.onDestroy()
    }

    private fun dp(v: Int) = ui.dp(v)

    // ---------------------------------------------------------------- шапка
    private fun buildHero(): View {
        heroInner = ui.vertical().apply { background = HeroDrawable(this@MainActivity, dpF(28f)) }

        val brandRow = ui.horizontal()
        val logo = ImageView(this).apply {
            setImageResource(R.drawable.ic_launcher_art)
            scaleType = ImageView.ScaleType.CENTER_CROP
            // показываем середину слоя иконки (как на рабочем столе)
            scaleX = 1.45f
            scaleY = 1.45f
        }
        val logoFrame = FrameLayout(this).apply {
            background = oval(Brand.SAND)
            outlineProvider = android.view.ViewOutlineProvider.BACKGROUND
            clipToOutline = true
            addView(logo, FrameLayout.LayoutParams(dp(50), dp(50)))
            foreground = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setStroke(dp(2), Brand.CREAM)
            }
        }
        brandRow.addView(logoFrame, LinearLayout.LayoutParams(dp(50), dp(50)))
        val titles = ui.vertical()
        titles.addView(ui.text("ATlate", 24f, android.graphics.Color.WHITE, Fonts.medium))
        titles.addView(ui.text(tr("Перевод манхвы прямо с экрана"), 13.5f, Brand.CREAM))
        brandRow.addView(titles, lp(0, weight = 1f).margins(this, start = 14))
        heroInner.addView(brandRow)

        statusChip = StatusChip(this)
        heroInner.addView(statusChip, lp(LinearLayout.LayoutParams.WRAP_CONTENT).margins(this, top = 22))

        modeSwitch = Segmented(this, listOf("shot" to tr("Скриншот"), "live" to "Live"), s.translateMode) { mode ->
            s.translateMode = mode
            updateModeHint()
            if (OverlayService.running) {
                toast(tr("Режим сменится при следующем запуске. Или переключите его в меню кнопки (долгое нажатие)."))
            }
        }
        heroInner.addView(modeSwitch, lp().margins(this, top = 16))

        startBtn = PillButton(this, "", R.drawable.ic_play, PillStyle.HERO, 56)
        startBtn.onClick { onStartClicked() }
        heroInner.addView(startBtn, lp().margins(this, top = 14))

        modeHint = ui.text("", 12.5f, Brand.CREAM).apply { alpha = 0.85f }
        heroInner.addView(modeHint, lp().margins(this, top = 12))
        updateModeHint()
        updateRunning()
        return heroInner
    }

    private fun updateModeHint() {
        modeHint.text = if (s.translateMode == "live")
            tr("Live: перевод появляется сам, когда страница перестаёт двигаться  ·  нажатие на кнопку — пауза  ·  долгое — меню")
        else
            tr("Скриншот: нажатие на «Аа» — перевести, ещё раз — убрать  ·  долгое нажатие — меню")
    }

    private fun updateRunning() {
        val running = OverlayService.running
        if (running == lastRunning) return
        lastRunning = running
        statusChip.set(running, if (running) tr("Работает — кнопка «Аа» на экране") else tr("Переводчик выключен"))
        if (running) startBtn.set(tr("Остановить переводчик"), R.drawable.ic_stop, PillStyle.HERO_OUTLINE)
        else startBtn.set(tr("Запустить переводчик"), R.drawable.ic_play, PillStyle.HERO)
    }

    // ---------------------------------------------------------------- быстрые действия
    private fun buildTiles(): View {
        val row = ui.horizontal().apply { gravity = Gravity.TOP }
        val tiles = listOf(
            Tile(this, tr("Перевести\nскриншот"), R.drawable.ic_image) { pickImage() },
            Tile(this, tr("Словарик"), R.drawable.ic_bookmark) { Dialogs.vocabulary(this) },
            Tile(this, tr("Как\nпользоваться"), R.drawable.ic_help) { showHelp() },
        )
        tiles.forEachIndexed { i, t ->
            row.addView(t, lp(0, weight = 1f).margins(this, start = if (i == 0) 0 else 10))
        }
        return row
    }

    // ---------------------------------------------------------------- языки
    private fun buildLanguages(): View {
        val card = ui.card()
        card.addView(ui.cardHeader(tr("Языки"), R.drawable.ic_lang, tr("Откуда и куда переводить")))
        val row = ui.horizontal()
        srcPicker = PickerView(this, tr("С ЯЗЫКА")) { pickSource() }
        tgtPicker = PickerView(this, tr("НА ЯЗЫК")) { pickTarget() }
        row.addView(srcPicker, lp(0, weight = 1f))
        row.addView(ui.icon(R.drawable.ic_arrow, T.c.primary, 20), LinearLayout.LayoutParams(dp(20), dp(20))
            .margins(this, 8, 0, 8, 0))
        row.addView(tgtPicker, lp(0, weight = 1f))
        card.addView(row, lp().margins(this, top = 14))
        val content = Dropdown(this, tr("ЧТО ПЕРЕВОДИМ"), listOf(
            Dropdown.Item("manhwa", tr("Манхва, манга, маньхуа"), tr("Облака с репликами, звуки, плашки"), ""),
            Dropdown.Item("screen", tr("Текст на экране"), tr("Статьи, чаты, игры, приложения — перевод прямо поверх текста"), ""),
        )) { s.contentMode = it }
        content.select(s.contentMode)
        card.addView(content, lp().margins(this, top = 12))
        renderLanguages()
        return card
    }

    private fun renderLanguages() {
        val name = Languages.src(s.sourceLang).name.substringBefore(" (")
        // в режиме «Авто» показываем и язык, который сейчас найден
        srcPicker.setValue(if (s.autoLang) trf("Авто · %s", I18n.lower(name)) else name)
        tgtPicker.setValue(Languages.tgt(s.targetLang).name)
        // у офлайн-переводчика список нужных языков зависит от выбранных
        if (::settingsUi.isInitialized) settingsUi.refreshOfflineIfActive()
    }

    private fun pickSource() {
        // первый пункт — «Авто»: язык определяется сам при переводе
        val items = (listOf(tr("Авто — определить по экрану")) + Languages.sources.map { it.name }).toTypedArray()
        val cur = if (s.autoLang) 0 else Languages.sources.indexOfFirst { it.code == s.sourceLang } + 1
        AlertDialog.Builder(this).setTitle(tr("Язык оригинала"))
            .setSingleChoiceItems(items, cur) { d, which ->
                if (which == 0) {
                    s.autoLang = true
                    // для выбора нужны все модели распознавания — просим скачать их заранее
                    Ocr.requestAllModules(this)
                } else {
                    s.autoLang = false
                    s.sourceLang = Languages.sources[which - 1].code
                    Ocr.requestModules(this, Languages.src(s.sourceLang))
                    GlossaryStore.switchUniversal(this, s)
                    titlesUi.refresh()
                }
                renderLanguages()
                d.dismiss()
            }.show()
    }

    private fun pickTarget() {
        val items = Languages.targets.map { it.name }.toTypedArray()
        val cur = Languages.targets.indexOfFirst { it.code == s.targetLang }
        AlertDialog.Builder(this).setTitle(tr("Переводить на"))
            .setSingleChoiceItems(items, cur) { d, which ->
                s.targetLang = Languages.targets[which].code
                renderLanguages()
                titlesUi.refreshAutoGlossary()       // глоссарий мог стать неподходящим (или снова подходящим)
                d.dismiss()
            }.show()
    }

    /** Сообщить переводчику, что контекст поменялся (он перечитает его из памяти). */
    private fun notifyContextChanged() {
        testPipeline?.reset()
        if (OverlayService.running) {
            startService(Intent(this, OverlayService::class.java).setAction(OverlayService.ACTION_RESET))
        }
    }

    // ================================================================ запуск плавающей кнопки
    private fun onStartClicked() {
        if (OverlayService.running) {
            startService(Intent(this, OverlayService::class.java).setAction(OverlayService.ACTION_STOP))
            main.postDelayed({ updateRunning() }, 300)
            return
        }
        if (!android.provider.Settings.canDrawOverlays(this)) {
            AlertDialog.Builder(this)
                .setTitle(tr("Нужно разрешение"))
                .setMessage(tr("Чтобы кнопка и перевод появлялись поверх читалки, разрешите приложению «Показ поверх других приложений». Затем вернитесь сюда и снова нажмите «Запустить»."))
                .setPositiveButton(tr("Открыть настройки")) { _, _ ->
                    startActivity(Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:$packageName")))
                }
                .setNegativeButton(tr("Отмена"), null)
                .show()
            return
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIF)
            return
        }
        requestCapture()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_NOTIF) requestCapture()
    }

    private fun requestCapture() {
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val intent = if (Build.VERSION.SDK_INT >= 34) {
            // весь экран, а не одно приложение — иначе координаты области не совпадут
            mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else {
            mpm.createScreenCaptureIntent()
        }
        startActivityForResult(intent, REQ_CAPTURE)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        when (requestCode) {
            REQ_CAPTURE -> {
                if (resultCode != RESULT_OK || data == null) {
                    toast(tr("Без разрешения на запись экрана переводчик не сможет видеть текст"))
                    return
                }
                val i = Intent(this, OverlayService::class.java)
                    .setAction(OverlayService.ACTION_START)
                    .putExtra(OverlayService.EXTRA_CODE, resultCode)
                    .putExtra(OverlayService.EXTRA_DATA, data)
                startForegroundService(i)
                toast(tr("Готово! Откройте читалку и нажмите на кнопку «Аа»"))
                main.postDelayed({ updateRunning(); moveTaskToBack(true) }, 400)
            }
            REQ_PICK -> data?.data?.let { translateImage(it) }
            REQ_SYNC_EXPORT -> if (resultCode == RESULT_OK) data?.data?.let { syncUi.exportFile(it) }
            REQ_SYNC_IMPORT -> if (resultCode == RESULT_OK) data?.data?.let { syncUi.importFile(it) }
        }
    }

    // ================================================================ проверка на картинке
    private fun pickImage() {
        startActivityForResult(Intent(Intent.ACTION_GET_CONTENT).setType("image/*"), REQ_PICK)
    }

    private fun handleShare(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND || intent.type?.startsWith("image/") != true) return
        val uri: Uri? = if (Build.VERSION.SDK_INT >= 33) {
            intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        } else {
            @Suppress("DEPRECATION") intent.getParcelableExtra(Intent.EXTRA_STREAM)
        }
        if (uri != null) translateImage(uri)
    }

    private var shot: Bitmap? = null

    private fun translateImage(uri: Uri) {
        shot?.recycle()
        shot = null
        val progress = Dialogs.progress(this, tr("Распознаю и перевожу…"))
        thread {
            var img: Bitmap? = null
            val res: PageResult = try {
                val bmp = contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it) }
                if (bmp == null) {
                    PageResult(error = tr("Не удалось открыть картинку"))
                } else {
                    val soft = if (bmp.config == Bitmap.Config.ARGB_8888) bmp else bmp.copy(Bitmap.Config.ARGB_8888, false)
                    if (soft !== bmp) bmp.recycle()
                    val p = testPipeline ?: Pipeline(this).also { testPipeline = it }
                    val cropped = cropStatusBar(soft)
                    if (cropped !== soft) soft.recycle()
                    img = cropped
                    p.process(cropped, s)
                }
            } catch (e: Exception) {
                PageResult(error = trf("Ошибка: %s", e.message))
            }
            if (s.devMode) History.add(this, res, s, TitleStore.load(this, s.activeTitle)?.name ?: "")
            main.post {
                if (isFinishing || isDestroyed) {
                    img?.recycle()
                    return@post
                }
                shot?.recycle()
                shot = img
                if (progress.isShowing) progress.dismiss()
                Dialogs.result(this, res, shot)
            }
        }
    }

    /** Если это скриншот всего экрана — отрезаем строку состояния (часы, значки, заряд). */
    private fun cropStatusBar(bmp: Bitmap): Bitmap {
        val screenW = resources.displayMetrics.widthPixels
        val looksLikeScreenshot = kotlin.math.abs(bmp.width - screenW) <= 4 && bmp.height > bmp.width
        if (!looksLikeScreenshot) return bmp
        val id = resources.getIdentifier("status_bar_height", "dimen", "android")
        val barH = if (id > 0) resources.getDimensionPixelSize(id) else dp(28)
        if (barH <= 0 || barH >= bmp.height / 4) return bmp
        return Bitmap.createBitmap(bmp, 0, barH, bmp.width, bmp.height - barH)
    }

    private fun resetSession() {
        if (s.activeTitle.isNotBlank()) TitleStore.clearContext(this, s.activeTitle)
        notifyContextChanged()
        titlesUi.refresh()
        toast(tr("Контекст и кэш очищены — можно читать новый тайтл"))
    }

    private fun showHelp() = Dialogs.help(this)

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
}
