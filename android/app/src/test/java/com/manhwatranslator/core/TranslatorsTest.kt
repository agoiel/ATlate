package com.manhwatranslator.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.nio.charset.StandardCharsets

class TranslatorsTest {
    private val en = Languages.src("en")
    private val ko = Languages.src("ko")
    private val ru = Languages.tgt("ru")

    @Test
    fun llmPromptParseHandlesCodeFenceDetectedLangAndTerms() {
        val req = TranslateRequest(listOf("Hi", "Bye"), en, ru, collectTerms = true)
        val raw = """
            ```json
            {
              "source_language": "en",
              "translations": ["Привет", "Пока"],
              "terms": [{"source": "Guild", "target": "Гильдия", "note": "org"}]
            }
            ```
        """.trimIndent()
        val out = LlmPrompt.parse(raw, 2, req)
        assertEquals(listOf("Привет", "Пока"), out)
        assertEquals("en", req.detected)
        assertEquals(1, req.terms.size)
        assertEquals("Guild", req.terms[0].source)
        assertEquals("Гильдия", req.terms[0].target)
    }

    @Test(expected = TranslateException::class)
    fun llmPromptParseRejectsNonJson() {
        LlmPrompt.parse("Sorry, I cannot translate this.", 1)
    }

    @Test
    fun llmPromptInPartsSplitsBatchOnTruncationAndMergesTerms() {
        val req = TranslateRequest(listOf("A", "B", "C", "D"), en, ru, collectTerms = true)
        val askedSizes = mutableListOf<Int>()
        val out = LlmPrompt.inParts(req, "TestLLM") { part ->
            askedSizes.add(part.texts.size)
            if (part.texts.size > 2) {
                """{"translations": ["а", "б"]}""" to true
            } else {
                val trs = JSONArray(part.texts.map { it.lowercase() })
                val term = JSONObject().put("source", part.texts[0]).put("target", part.texts[0].lowercase())
                JSONObject()
                    .put("source_language", "en")
                    .put("translations", trs)
                    .put("terms", JSONArray().put(term))
                    .toString() to false
            }
        }
        assertEquals(listOf(4, 2, 2), askedSizes)
        assertEquals(listOf("a", "b", "c", "d"), out)
        assertEquals("en", req.detected)
        assertEquals(listOf("A", "C"), req.terms.map { it.source })
    }

    @Test
    fun llmPromptInPartsFullVisionMarksTruncatedWhenSalvaged() {
        val req = TranslateRequest(
            texts = emptyList(), src = ko, tgt = ru,
            imageJpeg = byteArrayOf(1, 2, 3), visionMode = Vision.FULL,
        )
        val salvagedJson = """{"source_language":"ko","items":[{"box":[10,10,100,100],"orig":"안녕","tr":"Привет","sfx":false},{"box":[10,200,100,300],"orig":"잘려"""
        val out = LlmPrompt.inParts(req, "VisionLLM") { salvagedJson to false }
        assertEquals(listOf("Привет"), out)
        assertEquals(1, req.visionItems.size)
        assertEquals("ko", req.detected)
        assertTrue(req.visionTruncated)
    }

    @Test
    fun buildBodyIncludesImageAndContextForGeminiOpenAiAndClaude() {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte())
        val req = TranslateRequest(
            texts = listOf("Hello"),
            src = en,
            tgt = ru,
            history = listOf("Prev" to "Ранее"),
            glossary = listOf(GlossaryEntry("Mana", "Мана")),
            imageJpeg = jpeg,
            visionMode = Vision.CONTEXT,
        )

        val gem = GeminiTranslator("k", "m").buildBody(req)
        val gemParts = gem.getJSONArray("contents").getJSONObject(0).getJSONArray("parts")
        assertEquals(2, gemParts.length())
        assertTrue(gemParts.getJSONObject(0).has("inline_data"))
        assertTrue(gemParts.getJSONObject(1).getString("text").contains("Ранее"))

        val oa = OpenAICompatTranslator("https://api.example.com/v1", "k", "gpt-4o-mini").buildBody(req)
        val oaUser = oa.getJSONArray("messages").getJSONObject(1).getJSONArray("content")
        assertEquals("image_url", oaUser.getJSONObject(0).getString("type"))
        assertTrue(oaUser.getJSONObject(1).getString("text").contains("Мана"))

        val cl = ClaudeTranslator("k", "claude-haiku-5-5").buildBody(req)
        val clUser = cl.getJSONArray("messages").getJSONObject(0).getJSONArray("content")
        assertEquals("image", clUser.getJSONObject(0).getString("type"))
        assertEquals("text", clUser.getJSONObject(1).getString("type"))
    }

    private fun withMockServer(
        handler: (auth: String, body: String) -> Pair<Int, String>,
        block: (baseUrl: String) -> Unit,
    ) {
        val ss = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
        val thread = Thread {
            while (!ss.isClosed) {
                val sock = try {
                    ss.accept()
                } catch (_: Exception) {
                    break
                }
                try {
                    sock.soTimeout = 5000
                    val inp = BufferedInputStream(sock.getInputStream())
                    val headerBytes = ByteArrayOutputStream()
                    var prev = 0
                    while (true) {
                        val b = inp.read()
                        if (b == -1) break
                        headerBytes.write(b)
                        prev = (prev shl 8) or (b and 0xFF)
                        if (prev == 0x0D0A0D0A) break
                    }
                    val headerText = String(headerBytes.toByteArray(), StandardCharsets.UTF_8)
                    var contentLength = 0
                    var auth = ""
                    for (line in headerText.split("\r\n")) {
                        val colon = line.indexOf(':')
                        if (colon <= 0) continue
                        val name = line.substring(0, colon).trim().lowercase()
                        val value = line.substring(colon + 1).trim()
                        if (name == "content-length") contentLength = value.toIntOrNull() ?: 0
                        if (name == "authorization") auth = value
                    }
                    val bodyBuf = ByteArray(contentLength)
                    var read = 0
                    while (read < contentLength) {
                        val r = inp.read(bodyBuf, read, contentLength - read)
                        if (r <= 0) break
                        read += r
                    }
                    val reqBody = String(bodyBuf, 0, read, StandardCharsets.UTF_8)
                    val (status, resp) = handler(auth, reqBody)
                    val respBytes = resp.toByteArray(StandardCharsets.UTF_8)
                    val statusText = if (status == 200) "OK" else "Error"
                    val respHead = "HTTP/1.1 $status $statusText\r\n" +
                        "Content-Type: application/json\r\n" +
                        "Content-Length: ${respBytes.size}\r\n" +
                        "Connection: close\r\n\r\n"
                    sock.getOutputStream().use { out ->
                        out.write(respHead.toByteArray(StandardCharsets.US_ASCII))
                        out.write(respBytes)
                        out.flush()
                    }
                } catch (_: Exception) {
                } finally {
                    try {
                        sock.close()
                    } catch (_: Exception) {
                    }
                }
            }
        }.apply {
            isDaemon = true
            start()
        }
        try {
            block("http://127.0.0.1:${ss.localPort}/v1")
        } finally {
            try {
                ss.close()
            } catch (_: Exception) {
            }
            thread.join(1000)
        }
    }

    @Test
    fun openAiCompatHandlesArrayContentNullContentAndContextVisionFallback() {
        val prevInterval = RateLimit.intervalMs
        RateLimit.intervalMs = 0L
        val mode = arrayOf("array")
        val seenAuth = mutableListOf<String>()
        val seenBodies = mutableListOf<String>()

        try {
            withMockServer(
                handler = { auth, reqBody ->
                    seenAuth.add(auth)
                    seenBodies.add(reqBody)
                    when (mode[0]) {
                        "array" -> 200 to """{"choices":[{"message":{"content":[{"type":"text","text":"{\"translations\": ["},{"type":"text","text":null},{"type":"image_url","text":"ignored"},{"type":"text","text":"\"Ок\"]}"}]},"finish_reason":"stop"}]}"""
                        "null" -> 200 to """{"choices":[{"message":{"content":null},"finish_reason":"stop"}]}"""
                        "vision_fallback" -> {
                            if (reqBody.contains("image_url")) 400 to """{"error":{"message":"images not supported"}}"""
                            else 200 to """{"choices":[{"message":{"content":"{\"translations\": [\"С фолбэком\"]}"},"finish_reason":"stop"}]}"""
                        }
                        else -> 500 to "{}"
                    }
                },
            ) { baseUrl ->
                val tor = OpenAICompatTranslator(baseUrl, "sk-local-test", "test-model")

                // 1. content как массив частей (как у части OpenAI-совместимых провайдеров)
                val out = tor.translate(TranslateRequest(listOf("Ok"), en, ru))
                assertEquals(listOf("Ок"), out)
                assertEquals("Bearer sk-local-test", seenAuth.first())

                // 2. content == null даёт понятную TranslateException
                mode[0] = "null"
                try {
                    tor.translate(TranslateRequest(listOf("Ok"), en, ru))
                    fail("Expected TranslateException on null content")
                } catch (_: TranslateException) {
                }

                // 3. HTTP 400 на Context Vision откатывается на текстовый запрос и ставит visionFallback=true
                mode[0] = "vision_fallback"
                val vreq = TranslateRequest(
                    listOf("Hello"), en, ru,
                    imageJpeg = byteArrayOf(1, 2, 3), visionMode = Vision.CONTEXT,
                )
                val vout = tor.translate(vreq)
                assertEquals(listOf("С фолбэком"), vout)
                assertTrue(vreq.visionFallback)
                assertFalse(seenBodies.last().contains("image_url"))
            }
        } finally {
            RateLimit.intervalMs = prevInterval
        }
    }

    @Test
    fun translateJoinedSplitsLongBatchesAndFallsBackOnMismatch() {
        // 1. Нормальная склейка и разбивка по maxChars
        val calls = mutableListOf<String>()
        val res = translateJoined(listOf("one", "two", "three"), maxChars = 9) { batch ->
            calls.add(batch)
            batch.uppercase()
        }
        assertEquals(listOf("ONE", "TWO", "THREE"), res)
        assertEquals(listOf("one\ntwo", "three"), calls)

        // 2. Сервис вернул не то число строк → повтор по одной
        val singleCalls = mutableListOf<String>()
        val res2 = translateJoined(listOf("alpha", "beta"), maxChars = 100) { batch ->
            singleCalls.add(batch)
            if ("\n" in batch) "merged into one line" else "tr:$batch"
        }
        assertEquals(listOf("tr:alpha", "tr:beta"), res2)
        assertEquals(listOf("alpha\nbeta", "alpha", "beta"), singleCalls)
    }

    @Test
    fun languageCodeGuardsRejectUnsupportedLanguages() {
        assertEquals("RU", requireCode("RU", "DeepL", ru))
        assertEquals("EN", sourceCode("EN", "DeepL", en))

        val fil = Languages.src("fil")
        val be = Languages.tgt("be")
        assertTrue(fil.deepl.isEmpty())
        assertTrue(be.deepl.isEmpty())

        try {
            sourceCode(fil.deepl, "DeepL", fil)
            fail("Expected TranslateException for unsupported source lang")
        } catch (_: TranslateException) {
        }
        try {
            requireCode(be.deepl, "DeepL", be)
            fail("Expected TranslateException for unsupported target lang")
        } catch (_: TranslateException) {
        }
    }
}
