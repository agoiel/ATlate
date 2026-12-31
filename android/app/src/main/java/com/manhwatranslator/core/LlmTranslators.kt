package com.manhwatranslator.core

import org.json.JSONArray
import org.json.JSONObject
import java.util.Base64

// ==================================================================== ИИ-переводчики

object LlmPrompt {
    private fun isFullVision(req: TranslateRequest) = req.imageJpeg != null && req.visionMode == Vision.FULL

    fun system(req: TranslateRequest): String = when {
        isFullVision(req) -> if (req.screen) fullVisionScreenSystem(req) else fullVisionManhwaSystem(req)
        req.screen -> screenSystem(req)
        else -> manhwaSystem(req)
    }

    private fun fullVisionManhwaSystem(req: TranslateRequest): String {
        val sfxNote = if (req.skipSfx) "" else ", and sound effects (SFX)"
        val sfxExtra = if (req.skipSfx) "- Skip background sound effects (SFX); translate only dialogue, narration and captions.\n" else ""
        return """
You are an experienced translator of webtoons, manhwa, manga and manhua with strong visual reading skills.
Look at the attached page image, find all readable text blocks (speech bubbles, narration boxes, captions$sfxNote) in natural reading order, read the ${req.src.llm} text directly from the image, and translate each into natural, lively spoken ${req.tgt.llm}.

Rules:
- Use the artwork and previous context to resolve who speaks, gender, formal/informal address, and character tone.
- Always use the glossary translations for names and terms; inflect them according to ${req.tgt.llm} grammar.
- For every text block return its tight bounding box as integer coordinates [ymin, xmin, ymax, xmax] normalized to 0..1000 (0 = top/left edge, 1000 = bottom/right edge).
- Mark background sound effects (SFX) with "sfx": true; normal dialogue/captions with "sfx": false.
- Do not add notes, explanations or quotes. If there is no readable text on the image, return an empty "items" list.
$sfxExtra${extra(req)}- Answer ONLY with JSON: ${fullAnswer(req)}.
""".trim()
    }

    private fun fullVisionScreenSystem(req: TranslateRequest): String = """
You read and translate text directly from a phone screen image (apps, articles, chats, games, menus) from ${req.src.llm} into ${req.tgt.llm}.

Rules:
- Find all readable text blocks in natural reading order, read them accurately from the image, and translate each into natural ${req.tgt.llm}.
- Keep short UI labels short. Keep numbers, names, usernames, links and code as they are.
- Always use the glossary translations for names and terms.
- For every text block return its tight bounding box as integer coordinates [ymin, xmin, ymax, xmax] normalized to 0..1000 (0 = top/left edge, 1000 = bottom/right edge).
- Set "sfx": false for all blocks. If there is no readable text, return an empty "items" list.
${extra(req)}- Answer ONLY with JSON: ${fullAnswer(req)}.
""".trim()

    private fun fullAnswer(req: TranslateRequest): String {
        val parts = mutableListOf("\"items\": [{\"box\": [ymin, xmin, ymax, xmax], \"orig\": \"...\", \"tr\": \"...\", \"sfx\": false}]")
        if (detect(req)) parts.add("\"source_language\": \"xx\"")
        if (req.collectTerms) parts.add("\"terms\": [{\"source\": \"...\", \"target\": \"...\", \"note\": \"...\"}]")
        return "{" + parts.joinToString(", ") + "}"
    }

    private fun screenSystem(req: TranslateRequest): String = """
You translate text captured from a phone screen (apps, articles, chats, games, menus) from ${req.src.llm} into ${req.tgt.llm}.

Rules:
- The fragments are separate blocks of text in reading order. Translate each one accurately and naturally.
- The text comes from OCR and may contain recognition errors or broken line wraps. Silently fix obvious errors.
- Keep short UI labels short. Keep numbers, names, usernames, links and code as they are.
- Always use the glossary translations for names and terms.
- Do not add notes or explanations. Do not merge or split fragments.
${extra(req)}- Answer ONLY with JSON: ${answer(req)} — exactly ${req.texts.size} translations in the same order.
""".trim()

    private fun manhwaSystem(req: TranslateRequest): String = """
You are an experienced translator of webtoons, manhwa, manga and manhua.
Translate speech bubbles from ${req.src.llm} into ${req.tgt.llm}.

Rules:
- Write natural, lively spoken ${req.tgt.llm}, the way a good scanlation team would. Keep each character's tone.
- The bubbles are consecutive lines of the same scene, in reading order. Use them and the previous context to resolve who speaks, gender, and formal/informal address.
- The text comes from OCR and may contain recognition errors or broken line wraps. Silently fix obvious errors.
- Always use the glossary translations for names and terms; inflect them according to ${req.tgt.llm} grammar.
- Sound effects: translate briefly and expressively.
- Do not add notes, explanations or quotes. Do not merge or split bubbles.
${extra(req)}- Answer ONLY with JSON: ${answer(req)} — exactly ${req.texts.size} translations in the same order.
""".trim()

    private fun detect(req: TranslateRequest) = req.src.google == AUTO

    /**
     * Дополнительные правила. Авто-глоссарий: модель заодно называет новые имена и термины —
     * отдельного запроса нет, поэтому пополнение глоссария почти ничего не стоит.
     */
    private fun extra(req: TranslateRequest): String = buildString {
        if (req.imageJpeg != null && req.visionMode == Vision.CONTEXT) {
            append("- Visual context: an image of the page with numbered red boxes [1]..[${req.texts.size}] is attached (box [1] corresponds to bubble 0, [2] to bubble 1, etc.). Look at the artwork to determine who is speaking, character gender, age, relationships, formal/informal tone, and emotions.\n")
            append("- OCR correction from image: if the OCR text for a bubble is garbled, cut off, or wrong, read the actual text directly from its numbered box in the image and translate that instead.\n")
        }
        if (detect(req)) append("- The original language is not specified: detect it yourself and put its ISO 639-1 code into \"source_language\".\n")
        if (req.collectTerms) append("- Glossary building: in \"terms\" list proper names (characters, places, organizations, skills, items, titles, ranks) and recurring special terms that appear in these lines but are NOT in the glossary above. For each give \"source\" — exactly as written in the original lines, in base form without grammatical particles or case endings; \"target\" — the ${req.tgt.llm} translation you used; \"note\" — for people: gender and who they are, up to 5 words; otherwise what it is (place, skill, item…). Never include common words, interjections, sound effects, ordinary phrases or whole sentences. If there are none, return an empty list.\n")
    }

    private fun answer(req: TranslateRequest): String {
        val parts = mutableListOf("\"translations\": [\"...\", \"...\"]")
        if (detect(req)) parts.add("\"source_language\": \"xx\"")
        if (req.collectTerms) parts.add("\"terms\": [{\"source\": \"...\", \"target\": \"...\", \"note\": \"...\"}]")
        return "{" + parts.joinToString(", ") + "}"
    }

    fun user(req: TranslateRequest): String = buildString {
        if (req.glossary.isNotEmpty()) {
            appendLine("Glossary:")
            req.glossary.forEach { e -> appendLine("- ${e.source} → ${e.target}" + if (e.note.isNotBlank()) "  (${e.note})" else "") }
            appendLine()
        }
        if (req.history.isNotEmpty()) {
            appendLine("Previous lines (context only, do not translate):")
            req.history.forEach { (o, t) -> appendLine("- $o → $t") }
            appendLine()
        }
        if (isFullVision(req)) {
            append("Find and translate all text blocks in the attached image.")
        } else {
            appendLine("Bubbles to translate (${req.texts.size}):")
            append(JSONArray(req.texts).toString(1))
        }
    }

    private fun part(req: TranslateRequest, a: Int, b: Int) = TranslateRequest(
        req.texts.subList(a, b), req.src, req.tgt, req.history, req.glossary, req.anchored?.subList(a, b),
        req.screen, req.collectTerms, imageJpeg = null, visionMode = Vision.OFF)

    /**
     * Перевод страницы ИИ-переводчиком; длинная страница, ответ на которую оборвался, — по частям.
     * Ответ модели ограничен по длине: на странице с большим количеством текста он мог оборваться
     * посреди JSON, и пропадал перевод всей страницы. ask(часть) → (текст ответа, ответ оборван).
     */
    fun inParts(req: TranslateRequest, title: String, ask: (TranslateRequest) -> Pair<String, Boolean>): List<String> {
        req.terms = emptyList()
        req.visionItems = emptyList()
        req.visionFallback = false
        req.visionTruncated = false
        if (isFullVision(req)) {
            val (raw, truncated) = ask(req)
            val parsed = Vision.parseFullJsonWithMeta(raw)
            req.visionItems = parsed.items
            if (parsed.detected.isNotBlank()) req.detected = parsed.detected
            req.terms = parsed.terms
            req.visionTruncated = truncated || parsed.salvaged
            return parsed.items.map { it.tr }
        }
        return split(req, req, title, 0, ask)
    }

    private fun split(root: TranslateRequest, req: TranslateRequest, title: String, depth: Int,
                      ask: (TranslateRequest) -> Pair<String, Boolean>): List<String> {
        val n = req.texts.size
        val (raw, truncated) = ask(req)
        val list = read(raw, req)
        val problem = when {
            list == null -> if (truncated) tr("ответ оборвался — слишком длинная страница")
                            else tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз.")
            n > 1 && truncated -> tr("ответ оборвался — слишком длинная страница")
            n > 1 && list.length() < n -> tr("в ответе не все переводы")
            else -> null
        }
        if (problem == null) {
            if (req.detected.isNotBlank()) root.detected = req.detected
            if (req !== root) root.terms = root.terms + req.terms
            val out = (0 until list!!.length()).map { list.optString(it).trim() }.toMutableList()
            while (out.size < n) out.add("")
            return out.take(n)
        }
        if (n < 2 || depth >= 3) throw TranslateException("$title: $problem")
        if (req === root) root.terms = emptyList()     // термины из неполного ответа не берём
        val mid = n / 2
        return split(root, part(req, 0, mid), title, depth + 1, ask) + split(root, part(req, mid, n), title, depth + 1, ask)
    }

    /** Ответ модели → переводы; язык оригинала и новые термины кладутся в req. */
    fun parse(raw: String, n: Int, req: TranslateRequest? = null): List<String> {
        val list = read(raw, req) ?: throw TranslateException(tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз."))
        val out = (0 until list.length()).map { list.optString(it).trim() }.toMutableList()
        while (out.size < n) out.add("")
        return out.take(n)
    }

    /** Список переводов из ответа (null — не JSON); язык оригинала и термины — в req. */
    private fun read(raw: String, req: TranslateRequest?): JSONArray? {
        var text = raw.trim().replace(Regex("^```(?:json)?|```$", RegexOption.MULTILINE), "").trim()
        fun json(t: String): Pair<JSONArray?, JSONObject?> =
            if (t.startsWith("[")) JSONArray(t) to null else JSONObject(t).let { it.optJSONArray("translations") to it }
        val (list, obj) = try {
            json(text)
        } catch (e: Exception) {
            val m = Regex("\\{.*\\}|\\[.*\\]", RegexOption.DOT_MATCHES_ALL).find(text)
            text = m?.value ?: ""
            try {
                json(text)
            } catch (e2: Exception) {
                null to null
            }
        }
        if (list == null) return null
        if (req != null && obj != null) {
            req.detected = obj.optString("source_language").trim().take(8)
            val arr = obj.optJSONArray("terms")
            if (arr != null) req.terms = (0 until arr.length()).mapNotNull { i ->
                val t = arr.optJSONObject(i) ?: return@mapNotNull null
                GlossaryEntry(t.optString("source"), t.optString("target"), t.optString("note"), auto = true)
            }
        }
        return list
    }
}

class GeminiTranslator(private val key: String, private val model: String) : Translator {
    override val title = "Gemini"
    override val usesLlm = true

    override fun translate(req: TranslateRequest): List<String> {
        if (key.isBlank()) throw TranslateException(tr("Gemini: укажите API-ключ (aistudio.google.com)"))
        return LlmPrompt.inParts(req, title) { part -> ask(part) }
    }

    internal fun buildBody(req: TranslateRequest): JSONObject {
        val userParts = JSONArray()
        req.imageJpeg?.let { bytes ->
            val b64 = Base64.getEncoder().encodeToString(bytes)
            userParts.put(JSONObject().put("inline_data", JSONObject()
                .put("mime_type", "image/jpeg")
                .put("data", b64)))
        }
        userParts.put(JSONObject().put("text", LlmPrompt.user(req)))
        return JSONObject()
            .put("systemInstruction", JSONObject().put("parts", JSONArray().put(JSONObject().put("text", LlmPrompt.system(req)))))
            .put("contents", JSONArray().put(JSONObject().put("role", "user").put("parts", userParts)))
            .put("generationConfig", JSONObject().put("temperature", 0.3).put("responseMimeType", "application/json"))
    }

    private fun ask(req: TranslateRequest): Pair<String, Boolean> {
        val body = buildBody(req)
        val m = model.ifBlank { Settings.GEMINI_MODEL }.trim()
        val raw = try {
            Http.call("https://generativelanguage.googleapis.com/v1beta/models/$m:generateContent", "POST",
                mapOf("x-goog-api-key" to key.trim()), body.toString(), title)
        } catch (e: TranslateException) {
            // модель отключили или в названии опечатка — скажем прямо, а не «ошибка 404»
            if (e.code == 404) throw TranslateException(trf("Gemini: модель «%s» недоступна — её отключили или в названии опечатка. Укажите в настройках другую, например %s.",
                m, Settings.GEMINI_MODEL), 404)
            throw e
        }
        return try {
            val cand = JSONObject(raw).getJSONArray("candidates").getJSONObject(0)
            val parts = cand.getJSONObject("content").getJSONArray("parts")
            (0 until parts.length()).joinToString("") { parts.getJSONObject(it).optString("text") } to
                (cand.optString("finishReason") == "MAX_TOKENS")
        } catch (e: Exception) {
            throw TranslateException(tr("Gemini: пустой ответ"))
        }
    }
}

/** OpenAI, OpenRouter, DeepSeek и любые совместимые серверы. */
class OpenAICompatTranslator(private val baseUrl: String, private val key: String, private val model: String) : Translator {
    override val title = tr("OpenAI-совместимый")
    override val usesLlm = true

    override fun translate(req: TranslateRequest): List<String> {
        if (baseUrl.isBlank() || model.isBlank()) throw TranslateException(tr("Укажите адрес сервера и модель в настройках"))
        return LlmPrompt.inParts(req, title) { part -> ask(part) }
    }

    internal fun buildBody(req: TranslateRequest): JSONObject {
        val userContent: Any = req.imageJpeg?.let { bytes ->
            val b64 = Base64.getEncoder().encodeToString(bytes)
            JSONArray()
                .put(JSONObject().put("type", "image_url")
                    .put("image_url", JSONObject().put("url", "data:image/jpeg;base64,$b64").put("detail", "auto")))
                .put(JSONObject().put("type", "text").put("text", LlmPrompt.user(req)))
        } ?: LlmPrompt.user(req)
        return JSONObject()
            .put("model", model.trim())
            .put("temperature", 0.3)
            .put("messages", JSONArray()
                .put(JSONObject().put("role", "system").put("content", LlmPrompt.system(req)))
                .put(JSONObject().put("role", "user").put("content", userContent)))
    }

    internal fun parseChoice(raw: String): Pair<String, Boolean> {
        return try {
            val choice = JSONObject(raw).getJSONArray("choices").getJSONObject(0)
            val msg = choice.getJSONObject("message")
            val content = when (val c = msg.opt("content")) {
                is String -> c
                is JSONArray -> buildString {
                    for (i in 0 until c.length()) {
                        val part = c.optJSONObject(i) ?: continue
                        val type = part.optString("type", "text")
                        if (type == "text" || type == "output_text") {
                            val t = part.opt("text")
                            if (t is String) append(t)
                        }
                    }
                }
                else -> ""
            }
            if (content.isBlank()) throw TranslateException(tr("Сервер вернул неожиданный ответ"))
            content to (choice.optString("finish_reason") == "length")
        } catch (e: TranslateException) {
            throw e
        } catch (_: Exception) {
            throw TranslateException(tr("Сервер вернул неожиданный ответ"))
        }
    }

    private fun ask(req: TranslateRequest): Pair<String, Boolean> {
        val headers = if (key.isNotBlank()) mapOf("Authorization" to "Bearer ${key.trim()}") else emptyMap()
        val body = buildBody(req)
        val raw = try {
            Http.call("${baseUrl.trim().trimEnd('/')}/chat/completions", "POST", headers, body.toString(), title)
        } catch (e: TranslateException) {
            if (req.imageJpeg != null && req.visionMode == Vision.CONTEXT && (e.code == 400 || e.code == 422)) {
                req.visionFallback = true
                val textReq = TranslateRequest(req.texts, req.src, req.tgt, req.history, req.glossary,
                    req.anchored, req.screen, req.collectTerms, imageJpeg = null, visionMode = Vision.OFF)
                return ask(textReq)
            }
            throw e
        }
        return parseChoice(raw)
    }
}

/** Claude (Anthropic API). Учитывает контекст и глоссарий, как Gemini. */
class ClaudeTranslator(private val key: String, private val model: String) : Translator {
    override val title = "Claude"
    override val usesLlm = true

    override fun translate(req: TranslateRequest): List<String> {
        if (key.isBlank()) throw TranslateException(tr("Claude: укажите API-ключ (platform.claude.com)"))
        return LlmPrompt.inParts(req, title) { part -> ask(part) }
    }

    internal fun buildBody(req: TranslateRequest): JSONObject {
        val userContent: Any = req.imageJpeg?.let { bytes ->
            val b64 = Base64.getEncoder().encodeToString(bytes)
            JSONArray()
                .put(JSONObject().put("type", "image").put("source", JSONObject()
                    .put("type", "base64").put("media_type", "image/jpeg").put("data", b64)))
                .put(JSONObject().put("type", "text").put("text", LlmPrompt.user(req)))
        } ?: LlmPrompt.user(req)
        return JSONObject()
            .put("model", model.ifBlank { "claude-haiku-5-5" }.trim())
            .put("max_tokens", 4096)
            .put("temperature", 0.3)
            .put("system", LlmPrompt.system(req))
            .put("messages", JSONArray().put(JSONObject().put("role", "user").put("content", userContent)))
    }

    private fun ask(req: TranslateRequest): Pair<String, Boolean> {
        val body = buildBody(req)
        val raw = Http.call("https://api.anthropic.com/v1/messages", "POST",
            mapOf("x-api-key" to key.trim(), "anthropic-version" to "2023-06-01"), body.toString(), title)
        return try {
            val js = JSONObject(raw)
            val content = js.getJSONArray("content")
            (0 until content.length()).map { content.getJSONObject(it) }
                .filter { it.optString("type") == "text" }.joinToString("") { it.optString("text") } to
                (js.optString("stop_reason") == "max_tokens")
        } catch (e: Exception) {
            throw TranslateException(tr("Claude: неожиданный ответ сервера"))
        }
    }
}
