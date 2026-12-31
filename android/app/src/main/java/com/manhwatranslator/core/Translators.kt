package com.manhwatranslator.core

import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

class TranslateException(message: String, val code: Int = 0) : Exception(message)

class TranslateRequest(
    val texts: List<String>,
    val src: SourceLang,
    val tgt: TargetLang,
    val history: List<Pair<String, String>> = emptyList(),
    val glossary: List<GlossaryEntry> = emptyList(),
    /** тексты с подставленными якорями (для обычных переводчиков) */
    val anchored: List<String>? = null,
    /** обычный текст с экрана, а не облака манхвы */
    val screen: Boolean = false,
    /** ИИ-переводчик заодно называет новые имена и термины (авто-глоссарий) */
    val collectTerms: Boolean = false,
    /** Vision-режим (только для ИИ): JPEG-картинка и режим (off | context | full) */
    val imageJpeg: ByteArray? = null,
    val visionMode: String = Vision.OFF,
    /** для режима full: пропускать звуки (SFX) */
    val skipSfx: Boolean = false,
) {
    /** Язык оригинала, если его определял сам переводчик (код ISO). Заполняет переводчик. */
    var detected: String = ""
    /** Новые имена и термины от ИИ-переводчика (для авто-глоссария). Заполняет переводчик. */
    var terms: List<GlossaryEntry> = emptyList()
    /** Найденные облака в режиме Full Vision. Заполняет переводчик. */
    var visionItems: List<Vision.VisionItem> = emptyList()
    /** Модель не поддержала картинку — откатились на текстовый режим. */
    var visionFallback: Boolean = false
    /** Ответ Full Vision оборвался (показана только часть облаков). */
    var visionTruncated: Boolean = false
}

/** Код языка для сервиса; пустой — сервис этот язык не поддерживает. */
internal fun requireCode(code: String, service: String, lang: TargetLang): String {
    if (code.isBlank()) throw TranslateException(
        trf("%s не поддерживает перевод на язык «%s». Выберите другой переводчик.", service, lang.name))
    return code
}

/** Код языка оригинала для сервиса. AUTO — пусть сервис определит язык сам; пустой — не поддерживает. */
internal fun sourceCode(code: String, service: String, lang: SourceLang): String {
    if (code.isBlank()) throw TranslateException(
        trf("%s не поддерживает перевод с языка «%s». Выберите другой переводчик или язык «Латиница (язык определит переводчик)».",
            service, lang.name))
    return code
}

internal const val AUTO = Languages.AUTO

interface Translator {
    val title: String
    val usesLlm: Boolean get() = false
    fun translate(req: TranslateRequest): List<String>
}

// ==================================================================== HTTP

/**
 * Ограничитель частоты: между двумя запросами к сервису перевода проходит
 * не меньше заданной паузы. Запросы идут строго по очереди.
 */
object RateLimit {
    @Volatile var intervalMs: Long = 1000
    private var last = 0L

    @Synchronized
    fun await() {
        val wait = last + intervalMs - System.currentTimeMillis()
        if (wait > 0) {
            try {
                Thread.sleep(wait)
            } catch (e: InterruptedException) {
                Thread.currentThread().interrupt()
                throw e
            }
        }
        last = System.currentTimeMillis()
    }
}

internal object Http {
    /** Временные сбои сервиса: перегружен, ошибка на его стороне. Такие запросы повторяются с паузой. */
    private val retryCodes = setOf(500, 502, 503, 504, 529)
    private const val ATTEMPTS = 3
    /** Код ошибки «оборвалась связь» (повторяется) и «долго нет ответа» (не повторяется). */
    const val NO_CONNECTION = -1
    const val TIMEOUT = -2

    private val secretHeaders = setOf(
        "authorization", "x-api-key", "x-goog-api-key",
        "ocp-apim-subscription-key", "x-ncp-apigw-api-key",
    )

    /** Хост относится к локальной машине или частной домашней/офисной сети (RFC1918/loopback/link-local). */
    internal fun isLocalHost(host: String): Boolean {
        val h = host.trim().lowercase().removePrefix("[").removeSuffix("]").substringBefore('%').trimEnd('.')
        if (h.isEmpty()) return false
        if (h == "localhost" || h.endsWith(".localhost") || h.endsWith(".local")) return true
        // IPv4
        val parts = h.split('.')
        if (parts.size == 4) {
            val nums = parts.map { it.toIntOrNull() }
            if (nums.all { it != null && it in 0..255 }) {
                val a = nums[0]!!
                val b = nums[1]!!
                return a == 127 || a == 10 ||
                    (a == 192 && b == 168) ||
                    (a == 172 && b in 16..31) ||
                    (a == 169 && b == 254)
            }
        }
        // IPv6 loopback / ULA (fc00::/7) / link-local (fe80::/10)
        if (':' in h) {
            if (h == "::1" || h == "0:0:0:0:0:0:0:1") return true
            val first = h.substringBefore(':').toIntOrNull(16)
            if (first != null) {
                if ((first and 0xFE00) == 0xFC00) return true
                if ((first and 0xFFC0) == 0xFE80) return true
            }
        }
        return false
    }

    /** Запрещаем открытый http:// для внешних серверов (и особенно отправку API-ключей по http://). */
    internal fun checkUrlSecurity(url: String, headers: Map<String, String> = emptyMap()) {
        val parsed = try { URL(url) } catch (_: Exception) { return }
        if (!parsed.protocol.equals("http", ignoreCase = true)) return
        if (isLocalHost(parsed.host.orEmpty())) return
        val hasSecret = headers.entries.any { (k, v) ->
            v.isNotBlank() && k.lowercase() in secretHeaders
        }
        if (hasSecret) {
            throw TranslateException(tr("Нельзя отправлять API-ключ по незащищённому HTTP на внешний сервер. Используйте https://."))
        }
        throw TranslateException(tr("Открытый HTTP разрешён только для локальной сети. Используйте https://."))
    }

    /**
     * Запрос с повторами при временных сбоях. Раньше повторялся только ответ «слишком много
     * запросов», а перегрузка сервиса или оборванное соединение сразу давали ошибку на всю страницу.
     */
    fun call(url: String, method: String = "GET", headers: Map<String, String> = emptyMap(),
             body: String? = null, title: String): String {
        checkUrlSecurity(url, headers)
        var attempt = 1
        while (true) {
            try {
                return once(url, method, headers, body, title)
            } catch (e: TranslateException) {
                val pause = when {
                    // сервис попросил притормозить: ждём и пробуем ещё раз
                    e.code == 429 && attempt == 1 -> maxOf(3000L, RateLimit.intervalMs * 2)
                    e.code == NO_CONNECTION && attempt < ATTEMPTS -> 1500L * attempt
                    e.code in retryCodes && attempt < ATTEMPTS -> 2000L * attempt
                    else -> throw e
                }
                try {
                    Thread.sleep(pause)
                } catch (ie: InterruptedException) {
                    Thread.currentThread().interrupt()
                    throw TranslateException(trf("%s: запрос отменён", title))
                }
                attempt++
            }
        }
    }

    private fun once(url: String, method: String, headers: Map<String, String>, body: String?, title: String): String {
        RateLimit.await()
        val conn = try {
            URL(url).openConnection() as HttpURLConnection
        } catch (e: Exception) {
            throw TranslateException(trf("%s: неверный адрес", title))
        }
        try {
            conn.requestMethod = method
            conn.connectTimeout = 15000
            conn.readTimeout = 60000
            headers.forEach { (k, v) -> conn.setRequestProperty(k, v) }
            if (body != null) {
                conn.doOutput = true
                if (!headers.containsKey("Content-Type")) conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val stream = if (code < 400) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code >= 400) {
                val hint = when (code) {
                    401 -> tr("неверный API-ключ")
                    403 -> tr("доступ запрещён — проверьте ключ и регион")
                    // у ИИ-переводчиков так отвечают, когда модель отключили или в названии опечатка
                    404 -> tr("не найдено — проверьте адрес сервера и название модели")
                    429 -> tr("слишком много запросов или закончился лимит")
                    456 -> tr("закончился месячный лимит символов")
                    500, 502 -> tr("ошибка на стороне сервиса — попробуйте позже")
                    503, 529 -> tr("сервис перегружен — попробуйте позже")
                    504 -> tr("сервис не успел ответить — попробуйте позже")
                    else -> ""
                }
                // HTML-страницы ошибок не показываем — в них нет ничего полезного
                val details = if (text.trimStart().startsWith("<")) "" else text.take(200)
                throw TranslateException((trf("%s: ошибка %s — %s", title, code, hint) + "\n" + details).trim(), code)
            }
            return text
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
            throw TranslateException(trf("%s: запрос отменён", title))
        } catch (e: TranslateException) {
            throw e
        } catch (e: java.net.SocketTimeoutException) {
            // долгое ожидание не повторяем: это ещё столько же секунд
            throw TranslateException(trf("%s: сервис не ответил вовремя", title), TIMEOUT)
        } catch (e: Exception) {
            throw TranslateException(trf("%s: нет связи (%s)", title, e.javaClass.simpleName), NO_CONNECTION)
        } finally {
            conn.disconnect()
        }
    }

    fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")
}

// ==================================================================== реестр переводчиков

/** Описание переводчика для экрана настроек. */
data class TranslatorInfo(val key: String, val title: String, val subtitle: String, val group: String)

object Translators {
    val all get() = listOf(
        TranslatorInfo("google_free", "Google", tr("Без ключа · среднее качество"), tr("Бесплатно, без ключа")),
        TranslatorInfo("yandex", tr("Яндекс"), tr("Без ключа · хорошо знает русский"), tr("Бесплатно, без ключа")),
        TranslatorInfo("duckduckgo", "DuckDuckGo", tr("Без ключа · переводит через Bing"), tr("Бесплатно, без ключа")),
        TranslatorInfo("lingva", "Lingva", tr("Без ключа · Google через посредника, выручает при VPN"), tr("Бесплатно, без ключа")),
        TranslatorInfo("offline", tr("Офлайн"), tr("Без интернета · на телефоне, языки скачиваются один раз"), tr("Бесплатно, без ключа")),
        TranslatorInfo("deepl", "DeepL", tr("Ключ · 500 тыс. символов в месяц бесплатно"), tr("С ключом")),
        TranslatorInfo("microsoft", "Microsoft", tr("Ключ · 2 млн символов в месяц бесплатно"), tr("С ключом")),
        TranslatorInfo("papago", "Papago", tr("Ключ Naver Cloud · лучший для корейского"), tr("С ключом")),
        TranslatorInfo("gemini", "Gemini", tr("ИИ · есть бесплатный лимит"), tr("ИИ — понимают контекст")),
        TranslatorInfo("claude", "Claude", tr("ИИ · естественный живой перевод"), tr("ИИ — понимают контекст")),
        TranslatorInfo("openai", tr("OpenAI-совместимый"), tr("ИИ · OpenAI, OpenRouter, DeepSeek и другие"), tr("ИИ — понимают контекст")),
    )

    fun info(key: String): TranslatorInfo = all.firstOrNull { it.key == key } ?: all[0]

    /**
     * Перевести запрос выбранным переводчиком → (переводы, кто перевёл). Нет интернета, а языки
     * скачаны — переводит офлайн-переводчик; выбранный бесплатный не ответил — другие бесплатные.
     * Для словарика: ему не нужны ни кэш, ни контекст тайтла (см. Pipeline для страницы).
     */
    fun withFallback(ctx: android.content.Context, s: Settings, req: TranslateRequest): Pair<List<String>, String> {
        val tor = create(s)
        if (tor !is OfflineTranslator && s.freeFallback && !OfflineModels.online(ctx) && OfflineModels.ready(req.src, req.tgt)) {
            val off = OfflineTranslator()
            return off.translate(req) to off.title
        }
        try {
            return tor.translate(req) to tor.title
        } catch (err: TranslateException) {
            if (s.freeFallback && err.code == Http.NO_CONNECTION && tor !is OfflineTranslator && OfflineModels.ready(req.src, req.tgt)) {
                try {
                    val off = OfflineTranslator()
                    return off.translate(req) to off.title
                } catch (_: TranslateException) {
                }
            }
            val cur = s.translator.ifBlank { "google_free" }
            if (!s.freeFallback || cur !in Pipeline.FREE_TRANSLATORS || (cur == "yandex" && s.yandexKey.isNotBlank())) throw err
            for (name in Pipeline.FREE_TRANSLATORS) {
                if (name == cur) continue
                val alt: Translator = when (name) {
                    "yandex" -> YandexTranslator("", "")
                    "lingva" -> LingvaTranslator(s.lingvaUrl)
                    "duckduckgo" -> DuckDuckGoTranslator()
                    else -> GoogleFreeTranslator()
                }
                try { return alt.translate(req) to alt.title } catch (_: TranslateException) { }
            }
            throw err
        }
    }

    fun create(s: Settings): Translator = when (s.translator) {
        "yandex" -> YandexTranslator(s.yandexKey, s.yandexFolder)
        "duckduckgo" -> DuckDuckGoTranslator()
        "lingva" -> LingvaTranslator(s.lingvaUrl)
        "deepl" -> DeepLTranslator(s.deeplKey)
        "microsoft" -> MicrosoftTranslator(s.microsoftKey, s.microsoftRegion)
        "papago" -> PapagoTranslator(s.papagoId, s.papagoSecret)
        "gemini" -> GeminiTranslator(s.geminiKey, s.geminiModel)
        "claude" -> ClaudeTranslator(s.claudeKey, s.claudeModel)
        "openai" -> OpenAICompatTranslator(s.openaiUrl, s.openaiKey, s.openaiModel)
        "offline" -> OfflineTranslator()
        else -> GoogleFreeTranslator()
    }
}
