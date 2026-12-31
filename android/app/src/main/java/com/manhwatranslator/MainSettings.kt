package com.manhwatranslator

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.view.View
import android.widget.LinearLayout
import com.manhwatranslator.core.DevLog
import com.manhwatranslator.core.Enhance
import com.manhwatranslator.core.I18n
import com.manhwatranslator.core.Languages
import com.manhwatranslator.core.OfflineModels
import com.manhwatranslator.core.Settings
import com.manhwatranslator.core.Translators
import com.manhwatranslator.core.Vision
import com.manhwatranslator.core.tr
import com.manhwatranslator.core.trf

/** Карточки «Переводчик», «Тонкая настройка», «Для разработчиков» и «Обратная связь» на главном экране Android. */
class MainSettings(
    private val activity: Activity,
    private val s: Settings,
    private val ui: Ui,
    private val onRefreshAutoGlossary: () -> Unit,
    private val onCheckUpdates: (Boolean) -> Unit,
    private val onShowUpdate: () -> Unit,
    private val onToast: (String) -> Unit,
) {
    private lateinit var keysBox: LinearLayout
    private lateinit var translatorDropdown: Dropdown

    private fun dp(v: Int) = ui.dp(v)

    // ---------------------------------------------------------------- переводчик
    fun buildTranslatorCard(): View {
        val card = ui.card()
        card.addView(ui.cardHeader(tr("Переводчик"), R.drawable.ic_bolt, tr("Чем переводить текст облаков")))
        translatorDropdown = Dropdown(activity, tr("ПЕРЕВОДЧИК"),
            Translators.all.map { Dropdown.Item(it.key, it.title, it.subtitle, it.group) }) { selectTranslator(it) }
        card.addView(translatorDropdown, lp().margins(activity, top = 14))

        keysBox = ui.vertical()
        card.addView(keysBox, lp().margins(activity, top = 4))

        card.addView(View(activity).apply { setBackgroundColor(T.c.border) }, lp(h = dp(1)).margins(activity, top = 16))
        card.addView(Stepper(activity, tr("Контекст"), tr("Сколько прошлых реплик учитывать"), s.contextSize.toFloat(),
            1f, 0f, 40f, { it.toInt().toString() }) { s.contextSize = it.toInt() }, lp().margins(activity, top = 12))
        card.addView(Stepper(activity, tr("Пауза между запросами"), tr("Защищает от блокировки за частые запросы"),
            s.requestIntervalSec, 0.5f, 0f, 10f, { String.format(tr("%.1f с"), it) }) { s.requestIntervalSec = it },
            lp().margins(activity, top = 12))
        card.addView(SwitchRow(activity, tr("Запасные бесплатные переводчики"),
            tr("Если бесплатный переводчик не отвечает, перевести другим бесплатным; нет интернета — офлайн, если языки скачаны"),
            s.freeFallback) { s.freeFallback = it },
            lp().margins(activity, top = 8))
        selectTranslator(s.translator)
        return card
    }

    fun refreshOfflineIfActive() {
        if (::keysBox.isInitialized && s.translator == "offline") selectTranslator("offline")
    }

    private fun selectTranslator(key: String) {
        s.translator = key
        translatorDropdown.select(key)
        onRefreshAutoGlossary()       // пополнение глоссария работает только с ИИ-переводчиками
        keysBox.removeAllViews()
        fun field(label: String, value: String, hint: String, secret: Boolean = false, save: (String) -> Unit) {
            keysBox.addView(Field(activity, label, value, hint, secret) { save(it.trim()) }, lp().margins(activity, top = 12))
        }
        fun note(text: String) {
            keysBox.addView(ui.caption(text), lp().margins(activity, top = 12))
        }
        fun link(text: String, url: String) {
            val row = ui.horizontal().apply {
                isClickable = true
                background = pressable(null, activity.dpF(10f))
                setPadding(dp(4), dp(8), dp(4), dp(8))
                addView(ui.icon(R.drawable.ic_link, T.c.primary, 18))
                addView(ui.text(text, 14f, T.c.primary, Fonts.medium), lp(LinearLayout.LayoutParams.WRAP_CONTENT)
                    .margins(activity, start = 8))
                setOnClickListener {
                    try { activity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } catch (_: Exception) {}
                }
            }
            keysBox.addView(row, lp(LinearLayout.LayoutParams.WRAP_CONTENT).margins(activity, top = 6))
        }
        when (key) {
            "google_free" -> note(tr("Ключ не нужен. Это неофициальный способ: при VPN Google часто ограничивает запросы — тогда выберите Lingva или Яндекс."))
            "yandex" -> {
                note(tr("Работает без ключа. Если бесплатный способ перестанет отвечать, укажите ключ Yandex Cloud — тогда перевод пойдёт через официальный API (платно, по символам)."))
                field(tr("API-ключ Yandex Cloud (необязательно)"), s.yandexKey, "AQVN…", secret = true) { s.yandexKey = it }
                field(tr("ID каталога (нужен вместе с ключом)"), s.yandexFolder, "b1g…") { s.yandexFolder = it }
                link(tr("Как получить ключ"), "https://yandex.cloud/ru/docs/translate/quickstart")
            }
            "duckduckgo" -> note(tr("Ключ не нужен. DuckDuckGo переводит через Microsoft Bing. Способ неофициальный и может временно не отвечать."))
            "lingva" -> {
                note(tr("Ключ не нужен. Lingva — открытый посредник к Google Переводчику: Google видит запрос от сервера Lingva, а не от вас, поэтому ограничения VPN обычно не мешают."))
                field(tr("Адрес сервера Lingva"), s.lingvaUrl, "https://lingva.ml") {
                    s.lingvaUrl = it.ifEmpty { "https://lingva.ml" }
                }
                link(tr("Список других серверов"), "https://github.com/thedaviddelta/lingva-translate#instances")
            }
            "papago" -> {
                note(tr("Переводчик Naver — лучший для корейского. Нужна регистрация в Naver Cloud Platform. На русский Papago переводит только с корейского и английского."))
                field("Client ID", s.papagoId, "", secret = true) { s.papagoId = it }
                field("Client Secret", s.papagoSecret, "", secret = true) { s.papagoSecret = it }
                link(tr("Открыть Naver Cloud Platform"), "https://www.ncloud.com/product/aiService/papagoTranslation")
            }
            "claude" -> {
                field(tr("API-ключ Claude"), s.claudeKey, "sk-ant-…", secret = true) { s.claudeKey = it }
                field(tr("Модель"), s.claudeModel, "claude-haiku-5-5") { s.claudeModel = it.ifEmpty { "claude-haiku-5-5" } }
                link(tr("Получить ключ"), "https://platform.claude.com")
            }
            "deepl" -> {
                field(tr("API-ключ DeepL"), s.deeplKey, "xxxxxxxx-xxxx:fx", secret = true) { s.deeplKey = it }
                link(tr("Получить бесплатный ключ"), "https://www.deepl.com/pro-api")
            }
            "microsoft" -> {
                field(tr("Ключ Azure Translator"), s.microsoftKey, tr("ключ ресурса"), secret = true) { s.microsoftKey = it }
                field(tr("Регион"), s.microsoftRegion, "global") { s.microsoftRegion = it.ifEmpty { "global" } }
                link(tr("Открыть портал Azure"), "https://portal.azure.com")
            }
            "gemini" -> {
                field(tr("API-ключ Gemini"), s.geminiKey, "AIza…", secret = true) { s.geminiKey = it }
                field(tr("Модель"), s.geminiModel, Settings.GEMINI_MODEL) {
                    s.geminiModel = it.ifEmpty { Settings.GEMINI_MODEL }
                }
                link(tr("Получить ключ в Google AI Studio"), "https://aistudio.google.com/apikey")
            }
            "openai" -> {
                field(tr("Адрес сервера"), s.openaiUrl, "https://api.openai.com/v1") { s.openaiUrl = it }
                field(tr("API-ключ"), s.openaiKey, "sk-…", secret = true) { s.openaiKey = it }
                field(tr("Модель"), s.openaiModel, "gpt-4o-mini") { s.openaiModel = it }
            }
            "offline" -> buildOffline(::note)
        }
        if (key == "gemini" || key == "claude" || key == "openai") {
            val vmode = Vision.normalizeMode(s.visionMode)
            val vdd = Dropdown(activity, tr("ВИЗУАЛЬНЫЙ КОНТЕКСТ (VISION)"), listOf(
                Dropdown.Item(Vision.OFF, tr("Выкл (только текст)"),
                    tr("Быстрее и дешевле — в ИИ уходит только распознанный текст"), ""),
                Dropdown.Item(Vision.CONTEXT, tr("Контекст по картинке"),
                    tr("ИИ видит страницу с номерами облаков: пол, тон и правка ошибок OCR"), ""),
                Dropdown.Item(Vision.FULL, tr("Полный Vision (без OCR)"),
                    tr("ИИ сам ищет текст и звуки (SFX); точные рамки лучше всего у Gemini и Qwen-VL"), ""),
            )) { chosen ->
                s.visionMode = chosen
                selectTranslator(key)
            }
            vdd.select(vmode)
            keysBox.addView(vdd, lp().margins(activity, top = 14))
            if (vmode != Vision.OFF) {
                keysBox.addView(SwitchRow(
                    activity,
                    tr("Использовать Vision в режиме Live"),
                    tr("При прокрутке картинки отправляются в ИИ — заметно повышает расход токенов"),
                    s.visionInLive,
                ) { s.visionInLive = it }, lp().margins(activity, top = 6))
                if (vmode == Vision.FULL) {
                    note(tr("Для точных рамок в полном Vision лучше всего подходят Gemini и Qwen-VL."))
                }
            }
        }
    }

    /** Офлайн-переводчик: какие языки скачаны, кнопка «Скачать языки», удаление. */
    private fun buildOffline(note: (String) -> Unit) {
        note(tr("Переводит прямо на телефоне, без интернета: в поездке, в метро, без VPN и лимитов. Качество — как у простого машинного перевода. Языки нужно один раз скачать, около 30 МБ каждый."))
        val status = ui.caption("")
        keysBox.addView(status, lp().margins(activity, top = 10))
        val dl = PillButton(activity, tr("Скачать языки"), R.drawable.ic_download, PillStyle.TONAL, 44)
        keysBox.addView(dl, lp().margins(activity, top = 10))
        val del = ui.text(tr("Удалить скачанные языки"), 14f, T.c.primary, Fonts.medium).apply {
            isClickable = true
            background = pressable(null, activity.dpF(10f))
            setPadding(dp(4), dp(8), dp(4), dp(8))
        }
        keysBox.addView(del, lp(LinearLayout.LayoutParams.WRAP_CONTENT).margins(activity, top = 4))

        val src = Languages.src(s.sourceLang)
        val tgt = Languages.tgt(s.targetLang)
        // нужные языки: оригинал и перевод (для «Латиницы» язык оригинала станет известен только при переводе)
        val need = LinkedHashMap<String, String>()
        OfflineModels.code(src.code)?.let { need[it] = I18n.lower(src.name.substringBefore(" (")) }
        OfflineModels.code(tgt.code)?.let { need[it] = I18n.lower(tgt.name) }
        fun refresh() {
            OfflineModels.downloaded { have ->
                if (activity.isDestroyed) return@downloaded
                val missing = need.filterKeys { it !in have }
                status.text = when {
                    OfflineModels.code(tgt.code) == null ->
                        trf("Офлайн-переводчик не переводит на язык «%s» — выберите другой язык перевода.", tgt.name)
                    src.code != Languages.LATIN && OfflineModels.code(src.code) == null ->
                        trf("Офлайн-переводчик не переводит с языка «%s».", src.name)
                    missing.isEmpty() && src.code == Languages.LATIN ->
                        tr("Язык перевода скачан. Для «Латиницы» скачайте и язык оригинала: выберите его в списке «С языка».")
                    missing.isEmpty() -> trf("Готово к работе без интернета: %s.", need.values.joinToString(", "))
                    else -> trf("Нужно скачать: %s.", missing.values.joinToString(", "))
                }
                dl.visibility = if (missing.isEmpty()) View.GONE else View.VISIBLE
                dl.isEnabled = true
                del.visibility = if (have.any { it != "en" }) View.VISIBLE else View.GONE
            }
        }
        dl.onClick {
            val missing = need.keys.toList()
            dl.isEnabled = false
            status.text = tr("Скачиваю языки… Это займёт минуту-другую.")
            OfflineModels.download(missing) { err ->
                if (activity.isDestroyed) return@download
                if (err != null) onToast(trf("Не удалось скачать языки: %s", err))
                refresh()
            }
        }
        del.setOnClickListener {
            AlertDialog.Builder(activity).setTitle(tr("Удалить скачанные языки?"))
                .setMessage(tr("Перевод без интернета перестанет работать, пока языки не будут скачаны снова."))
                .setPositiveButton(tr("Удалить")) { _, _ -> OfflineModels.deleteAll { if (!activity.isDestroyed) refresh() } }
                .setNegativeButton(tr("Отмена"), null)
                .show()
        }
        refresh()
    }

    // ---------------------------------------------------------------- тонкая настройка
    fun buildTuningCard(): View {
        val card = ui.card()
        val header = ui.horizontal().apply { isClickable = true }
        header.addView(ui.cardHeader(tr("Тонкая настройка"), R.drawable.ic_tune, tr("Распознавание и вид перевода")),
            lp(0, weight = 1f))
        val chevron = ui.icon(R.drawable.ic_chevron, T.c.primary, 22)
        header.addView(chevron)
        card.addView(header)

        val body = ui.vertical().apply { visibility = View.GONE }
        val uiLang = Dropdown(activity, tr("ЯЗЫК ИНТЕРФЕЙСА"), listOf(
            Dropdown.Item("system", tr("Как в системе"), tr("Язык телефона"), ""),
            Dropdown.Item("ru", "Русский", "Russian", ""),
            Dropdown.Item("en", "English", "Английский", ""),
        )) { lang ->
            if (lang != s.uiLang) {
                s.uiLang = lang
                I18n.init(activity)
                activity.recreate()
            }
        }
        uiLang.select(s.uiLang)
        body.addView(uiLang, lp().margins(activity, top = 16))
        val modes = Dropdown(activity, tr("РАСПОЗНАВАНИЕ ТЕКСТА"), Enhance.modes.map {
            Dropdown.Item(it.first.toString(), it.second, it.third, "")
        }) { s.ocrMode = it.toInt() }
        modes.select(s.ocrMode.toString())
        body.addView(modes, lp().margins(activity, top = 16))
        body.addView(ui.caption(tr("Если текст на тёмном или пёстром фоне не находится, выберите режим потщательнее. Каждый проход добавляет примерно 0,2–0,4 с.")), lp().margins(activity, top = 6))
        body.addView(Stepper(activity, tr("Склейка строк"), tr("Больше — охотнее собирает строки в одно облако"),
            s.bubbleGap, 0.1f, 0.2f, 4f, { String.format("%.1f", it) }) { s.bubbleGap = it },
            lp().margins(activity, top = 16))
        body.addView(Stepper(activity, tr("Шрифт перевода"), tr("Максимальный размер"), s.maxFontSp.toFloat(),
            1f, 8f, 40f, { "${it.toInt()} sp" }) { s.maxFontSp = it.toInt() }, lp().margins(activity, top = 14))
        body.addView(SwitchRow(activity, tr("Не переводить звуки"), tr("Текст поверх рисунка, а не в облаке"), s.skipFreeText) {
            s.skipFreeText = it
        }, lp().margins(activity, top = 10))
        body.addView(SwitchRow(activity, tr("Выделять по всей ширине"), tr("Проводите только сверху вниз — ширина берётся вся"),
            s.fullWidthSelect) { s.fullWidthSelect = it }, lp().margins(activity, top = 2))
        body.addView(SwitchRow(activity, tr("Пропускать обрезанное"), tr("Текст, который режет край области"), s.skipCut) {
            s.skipCut = it
        }, lp().margins(activity, top = 2))
        body.addView(SwitchRow(activity, tr("Повторять наклон текста"), tr("Перевод под тем же углом, что и оригинал"),
            s.keepTilt) { s.keepTilt = it }, lp().margins(activity, top = 2))
        body.addView(SwitchRow(activity, tr("Исправлять ошибки КАПС-шрифта"),
            tr("Для английских сканов: правит случайные g/l/0/1 внутри заглавных слов (THIg lg → THIS IS)"),
            s.fixCapsOcr) { s.fixCapsOcr = it }, lp().margins(activity, top = 2))
        body.addView(SwitchRow(activity, tr("Слова на экране"),
            tr("Удержите палец на слове в переводе — появятся «Копировать» и «В словарик». Проведёте пальцем по плашке — перевод уберётся, листайте дальше"),
            s.wordTouch) { s.wordTouch = it }, lp().margins(activity, top = 2))
        body.addView(SwitchRow(activity, tr("Проверять обновления"), tr("Раз в день узнавать на GitHub, не вышла ли новая версия"),
            s.updateCheck) {
            s.updateCheck = it
            if (it) onCheckUpdates(true) else onShowUpdate()
        }, lp().margins(activity, top = 2))
        card.addView(body)

        header.setOnClickListener {
            val open = body.visibility != View.VISIBLE
            body.visibility = if (open) View.VISIBLE else View.GONE
            chevron.animate().rotation(if (open) 180f else 0f).setDuration(180).start()
        }
        return card
    }

    // ---------------------------------------------------------------- обратная связь
    fun buildFeedbackCard(): View {
        val card = ui.card()
        val header = ui.horizontal().apply { isClickable = true }
        // адрес — прямо в подписи: его видно, даже когда карточка свёрнута
        header.addView(ui.cardHeader(tr("Обратная связь"), R.drawable.ic_mail, MainActivity.FEEDBACK_EMAIL), lp(0, weight = 1f))
        val chevron = ui.icon(R.drawable.ic_chevron, T.c.primary, 22)
        header.addView(chevron)
        card.addView(header)
        val body = ui.vertical().apply { visibility = View.GONE }
        body.addView(ui.caption(tr("Нашли ошибку, есть идея или вопрос — напишите. Расскажите, что делали, когда случилась ошибка.")),
            lp().margins(activity, top = 12))
        body.addView(ui.text(MainActivity.FEEDBACK_EMAIL, 17f, T.c.text, Fonts.medium).apply { setTextIsSelectable(true) },
            lp().margins(activity, top = 8))
        val row = ui.horizontal()
        val write = PillButton(activity, tr("Написать письмо"), R.drawable.ic_mail, PillStyle.PRIMARY, 44)
        write.onClick {
            val subject = trf("ATlate %s: отзыв", BuildConfig.VERSION_NAME)
            val text = trf("Что случилось или что хочется улучшить:\n\n\nЧто делали перед этим:\n\n\nATlate %s · Android %s · %s\n",
                BuildConfig.VERSION_NAME, Build.VERSION.RELEASE, Build.MODEL)
            val mail = Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:")).apply {
                putExtra(Intent.EXTRA_EMAIL, arrayOf(MainActivity.FEEDBACK_EMAIL))
                putExtra(Intent.EXTRA_SUBJECT, subject)
                putExtra(Intent.EXTRA_TEXT, text)
            }
            try {
                activity.startActivity(Intent.createChooser(mail, tr("Написать письмо")))
            } catch (_: Exception) {
                copyToClipboard(activity, MainActivity.FEEDBACK_EMAIL,
                    trf("Почта не найдена — адрес скопирован: %s", MainActivity.FEEDBACK_EMAIL))
            }
        }
        val copy = PillButton(activity, tr("Скопировать адрес"), null, PillStyle.TONAL, 44)
        copy.onClick {
            copyToClipboard(activity, MainActivity.FEEDBACK_EMAIL,
                trf("Адрес скопирован: %s", MainActivity.FEEDBACK_EMAIL))
        }
        row.addView(write, lp(0, weight = 1f))
        row.addView(copy, lp(0, weight = 1f).margins(activity, start = 8))
        body.addView(row, lp().margins(activity, top = 12))
        card.addView(body)
        header.setOnClickListener {
            val open = body.visibility != View.VISIBLE
            body.visibility = if (open) View.VISIBLE else View.GONE
            chevron.animate().rotation(if (open) 180f else 0f).setDuration(180).start()
        }
        return card
    }

    // ---------------------------------------------------------------- для разработчиков
    fun buildDeveloperCard(): View {
        val card = ui.card()
        val header = ui.horizontal().apply { isClickable = true }
        header.addView(ui.cardHeader(tr("Для разработчиков"), R.drawable.ic_code,
            tr("Отладочная информация и проверка скорости")), lp(0, weight = 1f))
        val chevron = ui.icon(R.drawable.ic_chevron, T.c.primary, 22)
        header.addView(chevron)
        card.addView(header)

        val body = ui.vertical().apply { visibility = View.GONE }
        val extra = ui.vertical()
        body.addView(SwitchRow(activity, tr("Режим разработчика"),
            tr("Время каждого этапа, проходы распознавания, рамки строк и журнал"), s.devMode) {
            s.devMode = it
            extra.visibility = if (it) View.VISIBLE else View.GONE
        }, lp().margins(activity, top = 12))
        body.addView(SwitchRow(activity, tr("Параллельное распознавание"),
            tr("Проходы распознавания идут одновременно — быстрее на многоядерных телефонах"), s.parallelOcr) {
            s.parallelOcr = it
        }, lp().margins(activity, top = 2))

        extra.visibility = if (s.devMode) View.VISIBLE else View.GONE
        extra.addView(SwitchRow(activity, tr("Рамки распознанных строк"),
            tr("Поверх страницы, своим цветом для каждого прохода"), s.debugBoxes) {
            s.debugBoxes = it
        }, lp().margins(activity, top = 2))
        extra.addView(ui.caption(tr("После перевода внизу экрана появится панель с подробностями. Сравнить скорость «по очереди» и «параллельно» можно в меню плавающей кнопки (долгое нажатие).")),
            lp().margins(activity, top = 8))
        val row = ui.horizontal()
        val copyBtn = PillButton(activity, tr("Копировать журнал"), R.drawable.ic_link, PillStyle.TONAL, 44)
        copyBtn.onClick {
            val log = DevLog.read(activity)
            if (log.isBlank()) {
                onToast(tr("Журнал пуст: включите режим разработчика и выполните перевод"))
            } else {
                activity.getSystemService(android.content.ClipboardManager::class.java)
                    ?.setPrimaryClip(android.content.ClipData.newPlainText("ATlate log", log))
                onToast(tr("Журнал скопирован"))
            }
        }
        row.addView(copyBtn, lp(0, weight = 1f))
        val clearBtn = PillButton(activity, tr("Очистить"), R.drawable.ic_refresh, PillStyle.TONAL, 44)
        clearBtn.onClick {
            DevLog.clear(activity)
            onToast(tr("Журнал очищен"))
        }
        row.addView(clearBtn, lp(0, weight = 1f).margins(activity, start = 8))
        extra.addView(row, lp().margins(activity, top = 12))
        val histBtn = PillButton(activity, tr("История переводов"), R.drawable.ic_book, PillStyle.TONAL, 44)
        histBtn.onClick { Dialogs.history(activity) }
        extra.addView(histBtn, lp().margins(activity, top = 8))
        body.addView(extra)
        card.addView(body)

        header.setOnClickListener {
            val open = body.visibility != View.VISIBLE
            body.visibility = if (open) View.VISIBLE else View.GONE
            chevron.animate().rotation(if (open) 180f else 0f).setDuration(180).start()
        }
        return card
    }
}
