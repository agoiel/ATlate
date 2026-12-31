package com.manhwatranslator.core

import org.json.JSONArray
import org.json.JSONObject

// ==================================================================== общий помощник «вся страница одним запросом»

/**
 * Переводит облака порциями: тексты склеиваются через перевод строки, ответ делится обратно.
 * Если сервис склеил строки и их число не совпало, порция переводится по одной.
 */
internal fun translateJoined(texts: List<String>, maxChars: Int, one: (String) -> String): List<String> {
    val clean = texts.map { it.replace('\n', ' ') }
    val chunks = ArrayList<MutableList<Int>>()
    var size = 0
    for (i in clean.indices) {
        val len = clean[i].length + 1
        if (chunks.isEmpty() || size + len > maxChars) {
            chunks.add(mutableListOf())
            size = 0
        }
        chunks.last().add(i)
        size += len
    }
    val out = arrayOfNulls<String>(clean.size)
    for (chunk in chunks) {
        val parts = one(chunk.joinToString("\n") { clean[it] }).split("\n").map { it.trim() }
            .filter { it.isNotEmpty() }
        if (parts.size == chunk.size) chunk.forEachIndexed { k, idx -> out[idx] = parts[k] }
        else for (idx in chunk) out[idx] = one(clean[idx]).trim()
    }
    return out.map { it.orEmpty() }
}

private fun simpleCode(google: String) = when (google) {
    "zh-CN", "zh-TW" -> "zh"
    else -> google
}

// ==================================================================== Google (без ключа)

/**
 * Бесплатный веб-эндпоинт Google без ключа. Неофициальный — может быть ограничен.
 * Все облака страницы уходят одним запросом (через перевод строки), а не по одному.
 */
class GoogleFreeTranslator : Translator {
    override val title = tr("Google (без ключа)")

    private fun request(text: String, sl: String, tl: String, req: TranslateRequest? = null): String {
        val url = "https://translate.googleapis.com/translate_a/single?client=gtx&dt=t" +
            "&sl=${Http.enc(sl)}&tl=${Http.enc(tl)}&q=${Http.enc(text)}"
        val raw = try {
            Http.call(url, title = title)
        } catch (e: TranslateException) {
            if (e.code == 429) {
                throw TranslateException(tr("Google временно ограничил бесплатные запросы с вашего адреса. Чаще всего так бывает при включённом VPN. Отключите VPN, подождите несколько минут или выберите другой переводчик (DeepL, Gemini)."), 429)
            }
            throw e
        }
        return try {
            val all = JSONArray(raw)
            // язык определял сам Google — он сообщает какой
            if (sl == AUTO && req != null && all.length() > 2 && all.opt(2) is String) req.detected = all.getString(2)
            val segs = all.getJSONArray(0)
            buildString {
                for (i in 0 until segs.length()) {
                    val seg = segs.optJSONArray(i) ?: continue
                    if (!seg.isNull(0)) append(seg.optString(0))
                }
            }
        } catch (e: Exception) {
            throw TranslateException(tr("Google: неожиданный ответ сервера"))
        }
    }

    override fun translate(req: TranslateRequest): List<String> {
        val texts = (req.anchored ?: req.texts).map { it.replace('\n', ' ') }
        val sl = req.src.google
        val tl = req.tgt.google
        // Делим на порции, чтобы адрес запроса не получился слишком длинным
        val chunks = ArrayList<MutableList<Int>>()
        var size = 0
        for (i in texts.indices) {
            val len = Http.enc(texts[i]).length + 3
            if (chunks.isEmpty() || size + len > 5000) {
                chunks.add(mutableListOf())
                size = 0
            }
            chunks.last().add(i)
            size += len
        }
        val out = arrayOfNulls<String>(texts.size)
        for (chunk in chunks) {
            val joined = chunk.joinToString("\n") { texts[it] }
            val parts = request(joined, sl, tl, req).split("\n").map { it.trim() }
            if (parts.size == chunk.size) {
                chunk.forEachIndexed { k, idx -> out[idx] = parts[k] }
            } else {
                // Google склеил строки — переводим эту порцию по одной
                for (idx in chunk) out[idx] = request(texts[idx], sl, tl, req).trim()
            }
        }
        return out.map { it.orEmpty() }
    }
}

// ==================================================================== DeepL и Microsoft

/** DeepL API. План Free — ключ оканчивается на :fx. */
class DeepLTranslator(private val key: String) : Translator {
    override val title = "DeepL"

    override fun translate(req: TranslateRequest): List<String> {
        if (key.isBlank()) throw TranslateException(tr("DeepL: укажите API-ключ в настройках"))
        val host = if (key.trim().endsWith(":fx")) "api-free.deepl.com" else "api.deepl.com"
        val sl = sourceCode(req.src.deepl, "DeepL", req.src)
        val body = JSONObject()
            .put("text", JSONArray(req.anchored ?: req.texts))
            .put("target_lang", requireCode(req.tgt.deepl, "DeepL", req.tgt))
        if (sl != AUTO) body.put("source_lang", sl)     // без него DeepL определяет язык сам
        if (req.history.isNotEmpty()) body.put("context", req.history.takeLast(8).joinToString("\n") { it.first })
        val raw = Http.call("https://$host/v2/translate", "POST",
            mapOf("Authorization" to "DeepL-Auth-Key ${key.trim()}"), body.toString(), title)
        val arr = JSONObject(raw).getJSONArray("translations")
        if (sl == AUTO && arr.length() > 0) req.detected = arr.getJSONObject(0).optString("detected_source_language")
        return (0 until arr.length()).map { arr.getJSONObject(it).getString("text") }
    }
}

/** Azure AI Translator. Бесплатный уровень F0 — 2 млн символов в месяц. */
class MicrosoftTranslator(private val key: String, private val region: String) : Translator {
    override val title = "Microsoft"

    override fun translate(req: TranslateRequest): List<String> {
        if (key.isBlank()) throw TranslateException(tr("Microsoft: укажите API-ключ в настройках"))
        val headers = mutableMapOf("Ocp-Apim-Subscription-Key" to key.trim())
        if (region.isNotBlank() && region != "global") headers["Ocp-Apim-Subscription-Region"] = region.trim()
        val body = JSONArray()
        (req.anchored ?: req.texts).forEach { body.put(JSONObject().put("Text", it)) }
        val sl = sourceCode(req.src.microsoft, "Microsoft", req.src)
        // без from Microsoft определяет язык сам
        val url = "https://api.cognitive.microsofttranslator.com/translate?api-version=3.0" +
            (if (sl == AUTO) "" else "&from=${Http.enc(sl)}") +
            "&to=${Http.enc(requireCode(req.tgt.microsoft, "Microsoft", req.tgt))}"
        val arr = JSONArray(Http.call(url, "POST", headers, body.toString(), title))
        if (sl == AUTO && arr.length() > 0) {
            req.detected = arr.getJSONObject(0).optJSONObject("detectedLanguage")?.optString("language").orEmpty()
        }
        return (0 until arr.length()).map {
            arr.getJSONObject(it).getJSONArray("translations").getJSONObject(0).getString("text")
        }
    }
}

// ==================================================================== Яндекс

/**
 * Яндекс Переводчик.
 * Без ключа — неофициальный бесплатный способ (как у мобильного приложения Яндекса).
 * С ключом — официальный Yandex Cloud Translate (нужны API-ключ и ID каталога).
 */
class YandexTranslator(private val key: String, private val folderId: String) : Translator {
    override val title = tr("Яндекс")
    private val ucid = java.util.UUID.randomUUID().toString().replace("-", "")

    override fun translate(req: TranslateRequest): List<String> {
        val texts = req.anchored ?: req.texts
        val sl = simpleCode(req.src.google)
        val tl = simpleCode(req.tgt.google)
        return if (key.isNotBlank()) cloud(texts, sl, tl, req) else free(texts, sl, tl, req)
    }

    private fun free(texts: List<String>, sl: String, tl: String, req: TranslateRequest): List<String> {
        val body = buildString {
            for (t in texts) append("text=").append(Http.enc(t.replace('\n', ' '))).append('&')
            // только язык перевода — тогда Яндекс определяет язык оригинала сам
            append("lang=").append(Http.enc(if (sl == AUTO) tl else "$sl-$tl"))
        }
        val raw = Http.call(
            "https://translate.yandex.net/api/v1/tr.json/translate?ucid=$ucid&srv=android&format=text",
            "POST", mapOf("Content-Type" to "application/x-www-form-urlencoded"), body, title)
        val arr = try {
            val o = JSONObject(raw)
            if (sl == AUTO) req.detected = o.optString("lang").substringBefore('-')
            o.getJSONArray("text")
        } catch (e: Exception) {
            throw TranslateException(tr("Яндекс: неожиданный ответ. Бесплатный способ мог перестать работать — укажите ключ Yandex Cloud или выберите другой переводчик."))
        }
        return texts.indices.map { arr.optString(it).trim() }
    }

    private fun cloud(texts: List<String>, sl: String, tl: String, req: TranslateRequest): List<String> {
        if (folderId.isBlank()) throw TranslateException(tr("Яндекс: для ключа Yandex Cloud укажите ID каталога"))
        val body = JSONObject()
            .put("folderId", folderId.trim())
            .put("targetLanguageCode", tl)
            .put("texts", JSONArray(texts))
        if (sl != AUTO) body.put("sourceLanguageCode", sl)     // без него Яндекс определяет язык сам
        val raw = Http.call("https://translate.api.cloud.yandex.net/translate/v2/translate", "POST",
            mapOf("Authorization" to "Api-Key ${key.trim()}"), body.toString(), title)
        val arr = JSONObject(raw).getJSONArray("translations")
        if (sl == AUTO && arr.length() > 0) req.detected = arr.getJSONObject(0).optString("detectedLanguageCode")
        return (0 until arr.length()).map { arr.getJSONObject(it).optString("text") }
    }
}

// ==================================================================== DuckDuckGo, Lingva, Papago

/** Переводчик DuckDuckGo (внутри — Microsoft Bing). Неофициальный, без ключа. */
class DuckDuckGoTranslator : Translator {
    override val title = "DuckDuckGo"

    private fun token(): String {
        val page = Http.call("https://duckduckgo.com/?q=translate&ia=web",
            headers = mapOf("User-Agent" to UA), title = title)
        return Regex("vqd=[\"']?([\\d-]+)").find(page)?.groupValues?.get(1)
            ?: throw TranslateException(tr("DuckDuckGo: не удалось начать сессию перевода. Попробуйте позже."))
    }

    override fun translate(req: TranslateRequest): List<String> {
        val from = sourceCode(req.src.microsoft, "DuckDuckGo", req.src)
        val vqd = token()
        val to = req.tgt.microsoft.ifBlank { req.tgt.google }
        return translateJoined(req.anchored ?: req.texts, 1500) { text ->
            // без from язык определяется сам
            val url = "https://duckduckgo.com/translation.js?vqd=${Http.enc(vqd)}&query=translate" +
                (if (from == AUTO) "" else "&from=${Http.enc(from)}") + "&to=${Http.enc(to)}"
            val raw = Http.call(url, "POST", mapOf("Content-Type" to "text/plain", "User-Agent" to UA), text, title)
            try {
                val o = JSONObject(raw)
                if (from == AUTO && o.optString("detected_language").isNotBlank()) req.detected = o.optString("detected_language")
                o.getString("translated")
            } catch (e: Exception) {
                throw TranslateException(tr("DuckDuckGo: неожиданный ответ сервера"))
            }
        }
    }

    private companion object {
        const val UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36"
    }
}

/**
 * Lingva — открытый посредник к Google Переводчику. Помогает, когда Google ограничивает
 * запросы напрямую (например, при VPN). Адрес сервера можно поменять в настройках.
 */
class LingvaTranslator(private val baseUrl: String) : Translator {
    override val title = "Lingva"

    private fun code(google: String) = when (google) {
        "zh-CN" -> "zh"
        "zh-TW" -> "zh_HANT"
        else -> google
    }

    override fun translate(req: TranslateRequest): List<String> {
        val base = baseUrl.trim().trimEnd('/').ifEmpty { "https://lingva.ml" }
        val sl = code(req.src.google)
        val tl = code(req.tgt.google)
        return translateJoined(req.anchored ?: req.texts, 1500) { text ->
            val q = java.net.URLEncoder.encode(text, "UTF-8").replace("+", "%20")
            val raw = Http.call("$base/api/v1/$sl/$tl/$q", title = title)
            val o = try { JSONObject(raw) } catch (e: Exception) {
                throw TranslateException(tr("Lingva: сервер ответил не JSON. Попробуйте другой адрес сервера."))
            }
            if (o.has("error")) throw TranslateException("Lingva: ${o.optString("error")}")
            if (sl == AUTO) o.optJSONObject("info")?.optString("detectedSource")?.takeIf { it.isNotBlank() }?.let { req.detected = it }
            o.optString("translation")
        }
    }
}

/** Papago (Naver Cloud) — сильнее всех в корейском. Нужны Client ID и Client Secret. */
class PapagoTranslator(private val id: String, private val secret: String) : Translator {
    override val title = "Papago"

    override fun translate(req: TranslateRequest): List<String> {
        if (id.isBlank() || secret.isBlank()) throw TranslateException(tr("Papago: укажите Client ID и Client Secret"))
        val headers = mapOf(
            "X-NCP-APIGW-API-KEY-ID" to id.trim(),
            "X-NCP-APIGW-API-KEY" to secret.trim(),
        )
        return translateJoined(req.anchored ?: req.texts, 4500) { text ->
            val body = JSONObject().put("source", req.src.google).put("target", req.tgt.google).put("text", text)
            val raw = Http.call("https://papago.apigw.ntruss.com/nmt/v1/translation", "POST", headers, body.toString(), title)
            try {
                val res = JSONObject(raw).getJSONObject("message").getJSONObject("result")
                if (req.src.google == AUTO && res.optString("srcLangType").isNotBlank()) req.detected = res.optString("srcLangType")
                res.getString("translatedText")
            } catch (e: Exception) {
                throw TranslateException(tr("Papago: неожиданный ответ сервера"))
            }
        }
    }
}
