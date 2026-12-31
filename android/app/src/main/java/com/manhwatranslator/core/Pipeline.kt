package com.manhwatranslator.core

import android.content.Context
import android.graphics.Bitmap
import java.security.MessageDigest

/**
 * Конвейер: картинка → строки (OCR) → облака → перевод.
 * Хранит кэш переводов и последние реплики для контекста. Если выбран тайтл,
 * контекст берётся из памяти телефона и сохраняется туда после каждого перевода.
 */
class Pipeline(private val ctx: Context) {
    private val ocr = Ocr(ctx)
    private val cache = object : LinkedHashMap<String, String>(256, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, String>?) = size > 3000
    }
    private val visionCache = Vision.FrameCache()
    private val history = ArrayDeque<Pair<String, String>>()
    private var loadedTitle: String? = null
    private var loadedStamp = 0L
    // автоопределение языка: подтверждён ли текущий язык (тогда пробовать остальные не нужно)
    private var autoOk = false
    // итоги последнего перевода: сколько терминов добавил авто-глоссарий, какой язык определил переводчик
    private var glossaryAdded = 0
    private var lastDetected = ""
    private var fallbackNote = ""
    private var autoSize = 0L
    private var autoNote = ""

    @Synchronized
    fun reset() {
        cache.clear()
        visionCache.clear()
        history.clear()
        loadedTitle = null
        loadedStamp = 0L
        autoOk = false
    }

    /**
     * Пробное распознавание всеми распознавателями; возвращает выбранный язык. Если уверенно
     * сказать нельзя (текста мало), остаётся текущий.
     */
    private fun pickLanguage(bitmap: Bitmap, current: SourceLang): SourceLang {
        val byScript = try { ocr.probe(bitmap) } catch (_: Exception) { emptyMap() }
        val texts = LinkedHashMap<String, String>()
        for (code in AutoLang.codes) texts[code] = byScript[Languages.src(code).script].orEmpty()
        val best = AutoLang.choose(texts, current.code)
        autoNote = trf("Язык: %s", AutoLang.describe(texts) + " → " + (best ?: "?"))
        return if (best == null) current else Languages.src(best)
    }

    /**
     * Распознавание с автоопределением языка. Проба всеми распознавателями делается не каждый раз,
     * а когда язык ещё не подтверждён или текст вышел непохожим на выбранный язык (или не нашёлся:
     * так бывает и на странице без текста, и когда текущий распознаватель не читает этот язык).
     */
    private fun recognizeAuto(bitmap: Bitmap, start: SourceLang, s: Settings, live: Boolean): Pair<SourceLang, OcrResult> {
        // другой размер картинки — выделили новую область: язык в ней может быть другим
        val size = bitmap.width.toLong() * 100_000L + bitmap.height
        if (size != autoSize) { autoSize = size; autoOk = false }
        autoNote = ""
        var lang = start
        var probed = false
        if (!autoOk) { lang = pickLanguage(bitmap, lang); probed = true }
        var res = ocr.recognize(bitmap, lang, s.ocrMode, s.parallelOcr, live)
        var state = AutoLang.fit(res.lines.joinToString(" ") { it.text }, lang.code)
        if (state != AutoLang.GOOD && !probed) {
            val other = pickLanguage(bitmap, lang)
            if (other.code != lang.code) {
                lang = other
                res = ocr.recognize(bitmap, lang, s.ocrMode, s.parallelOcr, live)
                state = AutoLang.fit(res.lines.joinToString(" ") { it.text }, lang.code)
            }
        }
        if (state == AutoLang.GOOD) autoOk = true else if (state == AutoLang.BAD) autoOk = false
        return lang to res
    }

    /** Подгрузить контекст активного тайтла, если он сменился или изменился на диске. */
    private fun syncTitle(s: Settings): String {
        val id = s.activeTitle
        val stamp = if (id.isBlank()) 0L else TitleStore.file(ctx, id).lastModified()
        if (id == loadedTitle && stamp == loadedStamp) return id
        cache.clear()
        visionCache.clear()
        history.clear()
        autoOk = false      // у другого тайтла язык может быть другим
        TitleStore.load(ctx, id)?.let { t ->
            cache.putAll(t.cache)
            history.addAll(t.history)
        }
        loadedTitle = id
        loadedStamp = stamp
        return id
    }

    private fun persistTitle(id: String) {
        if (id.isBlank()) return
        synchronized(TitleStore.lock) {
            val t = TitleStore.load(ctx, id) ?: return
            val diskStamp = TitleStore.file(ctx, id).lastModified()
            val mergedExternally = diskStamp != loadedStamp && loadedStamp > 0L
            if (mergedExternally) {
                // Файл обновился извне (например, синхронизацией) во время перевода — не затираем чужие записи
                val seen = HashSet(t.history)
                for (pair in history) {
                    if (seen.add(pair)) t.history.addLast(pair)
                }
                t.cache.putAll(cache)
            } else {
                t.history.clear()
                t.history.addAll(history)
                t.cache.clear()
                t.cache.putAll(cache)
            }
            TitleStore.save(ctx, t)
            if (mergedExternally) {
                history.clear()
                history.addAll(t.history)
                cache.clear()
                cache.putAll(t.cache)
            }
            if (id == loadedTitle) {
                loadedStamp = TitleStore.file(ctx, id).lastModified()
            }
        }
    }

    /**
     * Вызывать из фонового потока. timings — отметки, начатые раньше (например, снимок экрана);
     * live — запуск из режима Live (меньше одновременных проходов, чтобы не грелся телефон).
     */
    @Synchronized
    fun process(bitmap: Bitmap, s: Settings, translate: Boolean = true, timings: Timings = Timings(),
                live: Boolean = false, force: Boolean = false): PageResult {
        var src = Languages.src(s.sourceLang)
        val tgt = Languages.tgt(s.targetLang)
        val screen = s.contentMode == "screen"
        val t0 = System.currentTimeMillis()
        val titleId = syncTitle(s)
        var detected = ""

        if (isBlank(bitmap)) {
            return PageResult(blankFrame = true, error = tr("Снимок области получился однотонным (обычно чёрным). Похоже, приложение-читалка запрещает снимки экрана — так делают некоторые официальные приложения. Откройте тайтл в браузере или другой читалке."))
        }
        val activeTor = Translators.create(s)
        val vmode = Vision.effectiveMode(s.visionMode, activeTor.usesLlm, live, s.visionInLive)
        if (translate && vmode == Vision.FULL) {
            return processFullVision(bitmap, s, activeTor, src, tgt, screen, timings, t0, titleId, force)
        }
        val ocrRes = try {
            if (s.autoLang) {
                if (force) autoOk = false
                val (lang, res) = recognizeAuto(bitmap, src, s, live)
                if (lang.code != src.code) {
                    // язык на экране другой: запоминаем его и меняем универсальный глоссарий на подходящий
                    src = lang
                    detected = lang.code
                    s.sourceLang = lang.code
                    GlossaryStore.switchUniversal(ctx, s)
                }
                res
            } else ocr.recognize(bitmap, src, s.ocrMode, s.parallelOcr, live)
        } catch (e: OcrException) {
            timings.mark(tr("распознавание"))
            val msg = e.message ?: tr("Ошибка распознавания")
            return PageResult(error = msg, debug = DebugInfo(stages = timings.stages(), totalMs = timings.totalMs(), error = msg))
        }
        timings.mark(tr("распознавание"))
        val lines = ocrRes.lines
        val stats = ocrRes.stats.entries.joinToString(" · ") { (k, v) -> "${Ocr.scriptName(k)} $v" } +
            (if (s.autoLang && autoNote.isNotEmpty()) " · $autoNote" else "")
        val img = PixelImage.fromBitmap(bitmap)
        val bubbles = if (screen) {
            // обычный текст: строки собираются в абзацы, ничего не отбрасывается из-за фона или края
            Bubbles.group(lines, img, Bubbles.Params(joiner = src.joiner, rtl = false, gap = 0.9f,
                borderCheck = false, skipFreeText = false, skipCut = false, keepTilt = s.keepTilt))
        } else {
            Bubbles.group(lines, img, Bubbles.Params(
                joiner = src.joiner, rtl = src.rtl, gap = s.bubbleGap,
                skipFreeText = s.skipFreeText, skipCut = s.skipCut, keepTilt = s.keepTilt,
            ))
        }
        for (b in bubbles) {
            b.lang = Languages.detect(b.text, src).code
            if (!screen && s.fixCapsOcr && Languages.src(b.lang.ifEmpty { src.code }).isLatin) {
                b.text = Enhance.fixCapsArtifacts(b.text)
            }
            if (screen) b.kind = "screen"
        }
        timings.mark(tr("облака"))
        val t1 = System.currentTimeMillis()
        fun debug(hits: Int = 0, error: String = "") = DebugInfo(ocrRes.passes, timings.stages(), timings.totalMs(),
            ocrRes.threads, ocrRes.merge, lines.size, bubbles.size, hits, error)
        if (!translate) return PageResult(bubbles, ocrMs = t1 - t0, lineCount = lines.size, ocrStats = stats, debug = debug(),
            detectedLang = detected)

        val activeGlossary = s.glossary.takeIf { it.isNotBlank() }?.let { GlossaryStore.load(ctx, it) }?.takeIf { it.fits(s.targetLang) }
        var hits = 0
        val todo = ArrayList<Bubble>()
        for (b in bubbles) {
            if (!b.translatable) continue
            val hit = if (force) null else cache[key(s, b.text, activeGlossary, screen)]
            if (hit != null) { b.translation = hit; hits++ } else todo.add(b)
        }

        var error = ""
        glossaryAdded = 0
        lastDetected = ""
        fallbackNote = ""
        if (todo.isNotEmpty()) {
            try {
                // облака на разных языках переводятся отдельными запросами
                for ((code, group) in todo.groupBy { it.lang.ifEmpty { src.code } }) {
                    translateBubbles(group, s, Languages.src(code), tgt, bitmap, live, force)
                }
            } catch (e: TranslateException) {
                error = e.message ?: tr("Ошибка перевода")
            } catch (e: Exception) {
                error = trf("Ошибка перевода: %s", e.message)
            }
            persistTitle(titleId)
        }
        timings.mark(tr("перевод"))
        return PageResult(bubbles, error, hits, t1 - t0, System.currentTimeMillis() - t1, lines.size, stats,
            debug = debug(hits, error), detectedLang = detected, sourceDetected = lastDetected,
            glossaryAdded = glossaryAdded, fallback = fallbackNote)
    }

    /** Итог сравнения «по очереди» и «параллельно» на одной и той же картинке. */
    class Comparison(val sequentialMs: Long, val parallelMs: Long, val threads: Int, val same: Boolean,
                     val sequentialLines: Int, val parallelLines: Int, val differences: Int) {
        fun report(): String = buildString {
            append(trf("По очереди: %s мс", sequentialMs)).append('\n')
            append(trf("Параллельно (×%s): %s мс", threads, parallelMs)).append('\n')
            if (parallelMs > 0 && sequentialMs > 0) {
                val k = sequentialMs.toFloat() / parallelMs
                append(if (k >= 1f) trf("Быстрее в %s раза", String.format("%.1f", k))
                       else trf("Медленнее в %s раза", String.format("%.1f", 1f / k))).append('\n')
            }
            append(if (same) trf("Результат совпал: %s строк", parallelLines)
                   else trf("Результат различается: %s и %s строк, расхождений %s", sequentialLines, parallelLines, differences))
        }
    }

    /**
     * Распознать одну картинку по очереди и параллельно и сравнить время и результат.
     * Сначала один короткий прогон «на прогрев», чтобы загрузка моделей не попала в замер.
     */
    @Synchronized
    fun compare(bitmap: Bitmap, s: Settings): Comparison {
        val src = Languages.src(s.sourceLang)
        try { ocr.recognize(bitmap, src, Enhance.FAST, parallel = true) } catch (_: OcrException) {}
        fun run(parallel: Boolean): Pair<Long, OcrResult?> {
            val t = System.nanoTime()
            val r = try { ocr.recognize(bitmap, src, s.ocrMode, parallel) } catch (_: OcrException) { null }
            return (System.nanoTime() - t) / 1_000_000 to r
        }
        val (seqMs, seq) = run(false)
        val (parMs, par) = run(true)
        fun keys(r: OcrResult?) = r?.lines.orEmpty().map {
            "${it.text}|${(it.box.x / 4).toInt()}|${(it.box.y / 4).toInt()}|${(it.box.w / 4).toInt()}|${(it.box.h / 4).toInt()}"
        }.sorted()
        val a = keys(seq)
        val b = keys(par)
        val diff = (a - b.toSet()).size + (b - a.toSet()).size
        return Comparison(seqMs, parMs, par?.threads ?: 1, a == b, a.size, b.size, diff)
    }

    /** Однотонный кадр: разброс яркости почти нулевой. */
    private fun isBlank(bmp: Bitmap): Boolean {
        val small = Bitmap.createScaledBitmap(bmp, 32, maxOf(1, 32 * bmp.height / maxOf(1, bmp.width)), true)
        val px = IntArray(small.width * small.height)
        small.getPixels(px, 0, small.width, 0, 0, small.width, small.height)
        if (small !== bmp) small.recycle()
        var lo = 255
        var hi = 0
        for (c in px) {
            val v = (android.graphics.Color.red(c) + android.graphics.Color.green(c) + android.graphics.Color.blue(c)) / 3
            if (v < lo) lo = v
            if (v > hi) hi = v
        }
        return hi - lo < 10
    }

    private fun modelTag(s: Settings): String = when (s.translator) {
        "gemini" -> s.geminiModel.trim()
        "openai" -> s.openaiModel.trim()
        "claude" -> s.claudeModel.trim()
        else -> ""
    }

    private fun key(s: Settings, text: String, glossary: Glossary? = null, screen: Boolean = s.contentMode == "screen"): String =
        cacheKey(
            srcCode = Languages.detect(text, Languages.src(s.sourceLang)).code,
            tgtCode = s.targetLang,
            translator = s.translator,
            model = modelTag(s),
            text = text,
            glossary = glossary,
            screen = screen,
        )

    /** Добавить реплику в историю без дубликатов по оригиналу. */
    private fun remember(src: String, trText: String) = rememberHistory(history, src, trText)

    private fun processFullVision(
        bitmap: Bitmap,
        s: Settings,
        tor: Translator,
        src: SourceLang,
        tgt: TargetLang,
        screen: Boolean,
        timings: Timings,
        t0: Long,
        titleId: String,
        force: Boolean = false,
    ): PageResult {
        val glossFile = s.glossary
        val glossary = glossFile.takeIf { it.isNotBlank() }?.let { GlossaryStore.load(ctx, it) }?.takeIf { it.fits(s.targetLang) }
        val skipSfx = s.skipFreeText && !screen
        val frameHash = Vision.dhash(bitmap)
        val pixelImg = PixelImage.fromBitmap(bitmap)
        val mTag = modelTag(s)
        fun scopeFor(g: Glossary?): String {
            val gSig = g?.let { glossaryHash(it.entries) }.orEmpty()
            return "${src.code}>${tgt.code}|${s.translator}@$mTag|$glossFile:$gSig|$screen|$skipSfx|${bitmap.width}x${bitmap.height}"
        }
        val scope = scopeFor(glossary)
        val cached = visionCache.get(frameHash, scope, pixelImg)
        if (cached != null && !force) {
            timings.mark("Vision (cache)")
            val elapsed = System.currentTimeMillis() - t0
            val debug = DebugInfo(emptyList(), timings.stages(), timings.totalMs(), 1, MergeStats(),
                cached.size, cached.size, cached.size, "")
            return PageResult(cached, "", cached.size, 0L, elapsed, cached.size, "Vision · cache", debug = debug)
        }
        val skipSrcs = if (force && cached != null) cached.map { it.text }.toHashSet() else emptySet()

        RateLimit.intervalMs = (s.requestIntervalSec.coerceIn(0f, 30f) * 1000).toLong()
        val collect = glossary != null && glossary.auto && tor.usesLlm && !glossFile.startsWith("universal_")
        val glossEntries = if (glossary != null && !glossFile.startsWith("universal_")) glossary.entries.take(60) else emptyList()
        val n = s.contextSize
        val maxSide = s.visionMaxSide
        val ranges = Vision.sliceRanges(bitmap.width, bitmap.height)

        var error = ""
        var truncated = false
        glossaryAdded = 0
        lastDetected = ""
        fallbackNote = ""
        val allBubbles = ArrayList<Bubble>()
        val allMeta = ArrayList<Pair<Int, Float>>()
        val allTerms = ArrayList<GlossaryEntry>()
        try {
            for ((tileIdx, range) in ranges.withIndex()) {
                val (yStart, yEnd) = range
                val tile = if (yStart == 0 && yEnd == bitmap.height) bitmap
                else Bitmap.createBitmap(bitmap, 0, yStart, bitmap.width, yEnd - yStart)
                val jpeg = try {
                    Vision.prepareFullImage(tile, maxSide)
                } finally {
                    if (tile !== bitmap) tile.recycle()
                }
                val req = TranslateRequest(
                    texts = emptyList(), src = src, tgt = tgt,
                    history = historyForRequest(history, n, skipSrcs),
                    glossary = glossEntries, screen = screen, collectTerms = collect,
                    imageJpeg = jpeg, visionMode = Vision.FULL, skipSfx = skipSfx,
                )
                tor.translate(req)
                if (req.visionTruncated) truncated = true
                if (req.detected.isNotBlank()) lastDetected = req.detected
                if (req.terms.isNotEmpty()) allTerms.addAll(req.terms)
                val tileBubbles = Vision.parseBoxes(
                    req.visionItems, bitmap.width, yEnd - yStart, yOffset = yStart,
                    img = pixelImg, skipSfx = skipSfx, defaultLang = src, screen = screen,
                )
                for (b in tileBubbles) {
                    allBubbles.add(b)
                    allMeta.add(tileIdx to Vision.tileSeamMargin(b.box, yStart, yEnd, bitmap.height))
                }
            }
        } catch (e: TranslateException) {
            error = e.message ?: tr("Ошибка перевода")
        } catch (e: Exception) {
            error = trf("Ошибка перевода: %s", e.message)
        }
        if (error.isEmpty() && truncated) {
            error = tr("Ответ ИИ оборвался — показана только часть облаков. Попробуйте ещё раз.")
        }
        val bubbles = Vision.dedupeBubbles(allBubbles, tileMeta = allMeta)
        var postGlossary = glossary
        if (collect && allTerms.isNotEmpty()) {
            val fresh = GlossaryStore.load(ctx, glossFile)?.takeIf { it.auto && it.fits(tgt.code) }
            val added = fresh?.addTerms(allTerms, bubbles.map { it.text }).orEmpty()
            if (fresh != null && added.isNotEmpty()) {
                if (fresh.targetLang.isBlank()) fresh.targetLang = tgt.code
                try {
                    GlossaryStore.save(ctx, glossFile, fresh)
                    glossaryAdded += added.size
                    postGlossary = fresh
                } catch (_: Exception) {}
            }
        }
        if (error.isEmpty() && !truncated) {
            visionCache.put(frameHash, scopeFor(postGlossary), bubbles, pixelImg)
        }
        for (b in bubbles) {
            if (b.translation.isNotBlank()) {
                remember(b.text, b.translation)
            }
        }
        persistTitle(titleId)
        timings.mark("Vision")
        val elapsed = System.currentTimeMillis() - t0
        val debug = DebugInfo(emptyList(), timings.stages(), timings.totalMs(), 1, MergeStats(),
            bubbles.size, bubbles.size, 0, error)
        return PageResult(bubbles, error, 0, 0L, elapsed, bubbles.size, "Vision · ${ranges.size}x",
            debug = debug, sourceDetected = lastDetected, glossaryAdded = glossaryAdded, fallback = fallbackNote)
    }

    private fun translateBubbles(
        bubbles: List<Bubble>,
        s: Settings,
        src: SourceLang,
        tgt: TargetLang,
        bitmap: Bitmap? = null,
        live: Boolean = false,
        force: Boolean = false,
    ) {
        val texts = bubbles.map { it.text }
        RateLimit.intervalMs = (s.requestIntervalSec.coerceIn(0f, 30f) * 1000).toLong()
        val tor = Translators.create(s)
        // файл глоссария запоминаем: пока идёт запрос, в настройках могут выбрать другой
        val glossFile = s.glossary
        // глоссарий на другой язык не применяется: например, встроенный русский при переводе на английский
        val glossary = glossFile.takeIf { it.isNotBlank() }?.let { GlossaryStore.load(ctx, it) }?.takeIf { it.fits(s.targetLang) }
        val found = glossary?.find(texts) ?: emptyList()
        val anchored = if (glossary != null && !tor.usesLlm && found.isNotEmpty()) texts.map { glossary.applyAnchors(it) } else null
        val n = s.contextSize
        // авто-глоссарий — только с ИИ-переводчиками и не для встроенных универсальных глоссариев
        val collect = glossary != null && glossary.auto && tor.usesLlm && !glossFile.startsWith("universal_")
        val useContextVision = bitmap != null && Vision.effectiveMode(s.visionMode, tor.usesLlm, live, s.visionInLive) == Vision.CONTEXT
        val contextJpeg = if (useContextVision) Vision.prepareContextImage(bitmap!!, bubbles.map { it.box }, s.visionMaxSide) else null
        val req = TranslateRequest(
            texts = texts, src = src, tgt = tgt,
            history = historyForRequest(history, n, if (force) texts.toHashSet() else emptySet()),
            glossary = found, anchored = anchored,
            screen = s.contentMode == "screen",
            collectTerms = collect,
            imageJpeg = contextJpeg,
            visionMode = if (contextJpeg != null) Vision.CONTEXT else Vision.OFF,
        )
        var usedFallback = false
        val out = try {
            if (tor !is OfflineTranslator && s.freeFallback && !OfflineModels.online(ctx) && OfflineModels.ready(src, tgt)) {
                // нет интернета: сразу офлайн, не дожидаясь повторов запроса
                usedFallback = true
                fallbackNote = tr("Нет интернета — перевёл офлайн-переводчик")
                OfflineTranslator().translate(req)
            } else {
                tor.translate(req)
            }
        } catch (e: TranslateException) {
            usedFallback = true
            fallback(req, s, tor, e)
        }
        if (req.visionFallback && fallbackNote.isEmpty()) {
            fallbackNote = tr("Модель не поддерживает картинки — переведено текстом")
        }
        if (req.detected.isNotBlank()) lastDetected = req.detected
        var postGlossary = glossary
        if (collect && req.terms.isNotEmpty()) {
            // тот же файл, которым переводили, перечитываем: его могли изменить в редакторе,
            // а пополнение — выключить, пока шёл перевод
            val fresh = GlossaryStore.load(ctx, glossFile)?.takeIf { it.auto && it.fits(req.tgt.code) }
            val added = fresh?.addTerms(req.terms, texts).orEmpty()
            if (fresh != null && added.isNotEmpty()) {
                if (fresh.targetLang.isBlank()) fresh.targetLang = req.tgt.code     // термины переведены на этот язык
                try {
                    GlossaryStore.save(ctx, glossFile, fresh)
                    glossaryAdded += added.size
                    postGlossary = fresh
                } catch (_: Exception) {
                }
            }
        }
        bubbles.forEachIndexed { i, b ->
            val t = out.getOrNull(i).orEmpty()
            b.translation = t
            if (t.isNotBlank()) {
                // перевод запасного переводчика в кэш не идёт: когда выбранный снова заработает, переведёт он
                if (!usedFallback) cache[key(s, b.text, postGlossary, req.screen)] = t
                remember(b.text, t)
            }
        }
    }

    /**
     * Выбранный бесплатный переводчик не ответил — пробуем другие бесплатные. Бесплатные способы
     * неофициальные: Google ограничивает запросы при VPN, у Lingva падают серверы. Переводчики
     * с ключом не подменяются; Яндекс используется только бесплатным способом.
     */
    private fun fallback(req: TranslateRequest, s: Settings, failed: Translator, err: TranslateException): List<String> {
        // связь пропала посреди запроса: переводим на телефоне, если языки скачаны (любой переводчик
        // без интернета всё равно не ответит)
        if (s.freeFallback && err.code == Http.NO_CONNECTION && failed !is OfflineTranslator && OfflineModels.ready(req.src, req.tgt)) {
            try {
                val out = OfflineTranslator().translate(req)
                fallbackNote = tr("Нет интернета — перевёл офлайн-переводчик")
                return out
            } catch (_: TranslateException) {
            }
        }
        val cur = s.translator.ifBlank { "google_free" }
        val paidYandex = cur == "yandex" && s.yandexKey.isNotBlank()
        if (!s.freeFallback || cur !in FREE_TRANSLATORS || paidYandex) throw err
        for (name in FREE_TRANSLATORS) {
            if (name == cur) continue
            val alt: Translator = when (name) {
                "yandex" -> YandexTranslator("", "")
                "lingva" -> LingvaTranslator(s.lingvaUrl)
                "duckduckgo" -> DuckDuckGoTranslator()
                else -> GoogleFreeTranslator()
            }
            val out = try { alt.translate(req) } catch (_: TranslateException) { continue }
            fallbackNote = trf("%s не ответил — перевёл %s", failed.title, alt.title)
            return out
        }
        throw err
    }

    fun close() = ocr.close()

    companion object {
        /** Бесплатные переводчики без ключа — в этом порядке пробуются, если выбранный не ответил. */
        val FREE_TRANSLATORS = listOf("google_free", "yandex", "lingva", "duckduckgo")

        /** Короткий стабильный хэш записей глоссария (8 hex-символов SHA-256, совпадает с ПК-версией). */
        internal fun glossaryHash(entries: List<GlossaryEntry>): String {
            if (entries.isEmpty()) return ""
            val items = entries.map { "${it.source.trim().lowercase()}=${it.target.trim()}" }.toSortedSet()
            val bytes = MessageDigest.getInstance("SHA-256")
                .digest(items.joinToString("\n").toByteArray(Charsets.UTF_8))
            return bytes.take(4).joinToString("") { "%02x".format(it) }
        }

        /** Ключ кэша переводов: учитывает модель LLM, режим «Экран» и совпавшие с репликой термины глоссария. */
        internal fun cacheKey(
            srcCode: String,
            tgtCode: String,
            translator: String,
            model: String,
            text: String,
            glossary: Glossary? = null,
            screen: Boolean = false,
        ): String {
            val torTag = if (model.isNotBlank()) "$translator@$model" else translator
            val gSig = glossary?.let { glossaryHash(it.find(listOf(text))) }.orEmpty()
            val extra = (if (screen) "|s" else "") + (if (gSig.isNotEmpty()) "|g:$gSig" else "")
            val norm = text.replace(Regex("\\s+"), "").lowercase()
            return "$srcCode>$tgtCode|$torTag$extra|$norm"
        }

        /** Добавить реплику в историю без дубликатов по оригиналу, соблюдая лимит. */
        internal fun rememberHistory(
            history: ArrayDeque<Pair<String, String>>,
            src: String,
            trText: String,
            maxSize: Int = Title.MAX_HISTORY,
        ) {
            history.removeAll { it.first == src }
            history.addLast(src to trText)
            while (history.size > maxSize) history.removeFirst()
        }

        /** Собрать контекст для запроса, при повторе исключая переводимые сейчас оригиналы. */
        internal fun historyForRequest(
            history: Collection<Pair<String, String>>,
            limit: Int,
            excludeSrcs: Set<String> = emptySet(),
        ): List<Pair<String, String>> {
            if (limit <= 0) return emptyList()
            val filtered = if (excludeSrcs.isEmpty()) history.toList() else history.filter { it.first !in excludeSrcs }
            return filtered.takeLast(limit)
        }
    }
}
