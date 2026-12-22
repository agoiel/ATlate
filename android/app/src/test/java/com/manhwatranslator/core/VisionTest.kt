package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.util.Base64

class VisionTest {
    @Test
    fun normalizeModeAcceptsOnlyKnownModes() {
        assertEquals(Vision.OFF, Vision.normalizeMode(null))
        assertEquals(Vision.OFF, Vision.normalizeMode("unknown"))
        assertEquals(Vision.CONTEXT, Vision.normalizeMode("context"))
        assertEquals(Vision.FULL, Vision.normalizeMode(" FULL "))
    }

    @Test
    fun sliceRangesHandlesNormalAndTallWebtoon() {
        val normal = Vision.sliceRanges(800, 1200)
        assertEquals(listOf(0 to 1200), normal)

        val tall = Vision.sliceRanges(800, 4200, tileHeight = 1600, overlap = 160)
        assertTrue(tall.size >= 3)
        assertEquals(0, tall.first().first)
        assertEquals(4200, tall.last().second)
        assertTrue(tall[1].first < tall[0].second) // перекрытие между соседними тайлами
    }

    @Test
    fun parseFullJsonAndBoxesConvertsNormalizedCoords() {
        val raw = """
            ```json
            {
              "source_language": "ja",
              "items": [
                {"box": [100, 200, 300, 600], "orig": "おい！", "tr": "Эй!", "sfx": false},
                {"box": [500, 50, 650, 250], "orig": "ドン", "tr": "БАХ", "sfx": true},
                {"box": [800, 700, 750, 600], "orig": "テスト", "tr": "Тест", "sfx": false}
              ],
              "terms": [{"source": "魔王", "target": "Владыка демонов", "note": "title"}]
            }
            ```
        """.trimIndent()
        val (items, detected, terms) = Vision.parseFullJson(raw)
        assertEquals(3, items.size)
        assertEquals("ja", detected)
        assertEquals(1, terms.size)
        assertEquals("Владыка демонов", terms[0].target)

        val bubbles = Vision.parseBoxes(items, 1000, 2000, skipSfx = false, defaultLang = Languages.src("ja"))
        assertEquals(3, bubbles.size)
        assertEquals(200f, bubbles[0].box.x, 0.5f)
        assertEquals(200f, bubbles[0].box.y, 0.5f)
        assertEquals(400f, bubbles[0].box.w, 0.5f)
        assertEquals(400f, bubbles[0].box.h, 0.5f)
        assertTrue(bubbles[2].box.w > 0f && bubbles[2].box.h > 0f)

        val noSfx = Vision.parseBoxes(items, 1000, 2000, skipSfx = true, defaultLang = Languages.src("ja"))
        assertEquals(2, noSfx.size)
    }

    @Test
    fun parseFullJsonThrowsOnNonJson() {
        try {
            Vision.parseFullJson("not a json response")
            fail("Expected TranslateException")
        } catch (_: TranslateException) {
            // ok
        }
    }

    @Test
    fun dedupeBubblesKeepsRicherOverlap() {
        val b1 = Bubble(Box(100f, 100f, 200f, 80f), emptyList(), "A").apply { translation = "Кратко" }
        val b2 = Bubble(Box(105f, 102f, 198f, 80f), emptyList(), "A!").apply { translation = "Более полный перевод" }
        val b3 = Bubble(Box(500f, 500f, 150f, 60f), emptyList(), "B").apply { translation = "Другое" }
        val res = Vision.dedupeBubbles(listOf(b1, b2, b3))
        assertEquals(2, res.size)
        assertEquals("Более полный перевод", res[0].translation)
    }

    @Test
    fun multimodalBodiesIncludeBase64ImageForAllProviders() {
        val bytes = byteArrayOf(1, 2, 3, 4, 5)
        val b64 = Base64.getEncoder().encodeToString(bytes)
        val reqCtx = TranslateRequest(
            texts = listOf("안녕"), src = Languages.src("ko"), tgt = Languages.tgt("ru"),
            imageJpeg = bytes, visionMode = Vision.CONTEXT,
        )
        val reqFull = TranslateRequest(
            texts = emptyList(), src = Languages.src("ko"), tgt = Languages.tgt("ru"),
            imageJpeg = bytes, visionMode = Vision.FULL,
        )

        val gemBody = GeminiTranslator("k", "gemini-2.5-flash").buildBody(reqCtx)
        val gemInline = gemBody.getJSONArray("contents").getJSONObject(0).getJSONArray("parts")
            .getJSONObject(0).getJSONObject("inline_data")
        assertEquals("image/jpeg", gemInline.getString("mime_type"))
        assertEquals(b64, gemInline.getString("data"))

        val oaBody = OpenAICompatTranslator("https://api.openai.com/v1", "k", "gpt-4o-mini").buildBody(reqCtx)
        val oaImg = oaBody.getJSONArray("messages").getJSONObject(1).getJSONArray("content")
            .getJSONObject(0).getJSONObject("image_url").getString("url")
        assertEquals("data:image/jpeg;base64,$b64", oaImg)

        val clBody = ClaudeTranslator("k", "claude-haiku-5-5").buildBody(reqFull)
        val clSrc = clBody.getJSONArray("messages").getJSONObject(0).getJSONArray("content")
            .getJSONObject(0).getJSONObject("source")
        assertEquals("base64", clSrc.getString("type"))
        assertEquals("image/jpeg", clSrc.getString("media_type"))
        assertEquals(b64, clSrc.getString("data"))
        assertTrue(clBody.getString("system").contains("0..1000"))
        assertFalse(clBody.getString("system").contains("numbered red boxes"))
    }

    @Test
    fun dhashAndFrameCacheReuseSimilarFrames() {
        val grad = IntArray(72) { idx -> (idx % 9) * 28 }
        val inv = IntArray(72) { idx -> (8 - (idx % 9)) * 28 }
        val h1 = Vision.dhashFromGray(grad)
        val h2 = Vision.dhashFromGray(inv)
        assertEquals(0, Vision.hamming(h1, h1))
        assertEquals(64, Vision.hamming(h1, h2))

        val cache = Vision.FrameCache(maxSize = 2)
        val b = Bubble(Box(10f, 20f, 100f, 50f), emptyList(), "안녕").apply { translation = "Привет" }
        cache.put(h1, "scope1", listOf(b))

        // Похожий кадр (расстояние Хэмминга = 2 <= 4) попадает в кэш и возвращает независимую копию
        val hit = cache.get(h1 xor 0b101L, "scope1")
        assertTrue(hit != null && hit.size == 1 && hit[0].translation == "Привет")
        hit!![0].translation = "Изменено"
        assertEquals("Привет", cache.get(h1, "scope1")!![0].translation)

        // Другой scope или далёкий кадр — промах
        assertEquals(null, cache.get(h1, "scope2"))
        assertEquals(null, cache.get(h2, "scope1"))
    }

    @Test
    fun effectiveModeRespectsLiveToggle() {
        assertEquals(Vision.OFF, Vision.effectiveMode(Vision.FULL, usesLlm = true, live = true, visionInLive = false))
        assertEquals(Vision.FULL, Vision.effectiveMode(Vision.FULL, usesLlm = true, live = true, visionInLive = true))
        assertEquals(Vision.CONTEXT, Vision.effectiveMode(Vision.CONTEXT, usesLlm = true, live = false, visionInLive = false))
        assertEquals(Vision.OFF, Vision.effectiveMode(Vision.FULL, usesLlm = false, live = false, visionInLive = true))
    }

    @Test
    fun snapToBubbleTightensLooseBoxAndAvoidsWhitePageLeak() {
        val w = 400
        val h = 300
        val darkBg = 0xFF282828.toInt()
        val bubbleWhite = 0xFFFAFAFA.toInt()
        val textBlack = 0xFF141414.toInt()

        val px = IntArray(w * h) { darkBg }
        for (y in 80 until 200) for (x in 100 until 260) px[y * w + x] = bubbleWhite
        for (y in 125 until 145) for (x in 130 until 220) px[y * w + x] = textBlack
        val img = PixelImage(w, h, px)

        val loose = Box(85f, 70f, 190f, 145f)
        val snapped = Vision.snapToBubble(img, loose, bubbleWhite)
        assertTrue("snapped=$snapped", snapped.x in 98f..110f && snapped.y in 78f..90f)
        assertTrue("snapped=$snapped", snapped.x2 in 250f..262f && snapped.y2 in 190f..202f)

        // На открытом белом листе без контура рамка не должна «утекать»
        val openPx = IntArray(w * h) { 0xFFFFFFFF.toInt() }
        for (y in 120 until 140) for (x in 140 until 240) openPx[y * w + x] = textBlack
        val kept = Vision.snapToBubble(PixelImage(w, h, openPx), loose, 0xFFFFFFFF.toInt())
        assertEquals(loose, kept)
    }

    @Test
    fun parseFullJsonSalvagesTruncatedResponse() {
        val raw = """```json
            {"source_language": "ko", "items": [
              {"box": [10, 10, 100, 100], "orig": "안녕", "tr": "Привет", "sfx": false},
              {"box": [10, 200, 100, 300], "orig": "세상", "tr": "Мир", "sfx": false},
              {"box": [10, 400, 100, 500], "orig": "잘려""".trimIndent()
        val (items, detected, _) = Vision.parseFullJson(raw)
        assertEquals("ko", detected)
        assertEquals(2, items.size)
        assertEquals("Привет", items[0].tr)
        assertEquals("Мир", items[1].tr)

        val meta = Vision.parseFullJsonWithMeta(raw)
        assertTrue(meta.salvaged)

        val req = TranslateRequest(
            texts = emptyList(), src = Languages.src("ko"), tgt = Languages.tgt("ru"),
            imageJpeg = byteArrayOf(1, 2, 3), visionMode = Vision.FULL,
        )
        LlmPrompt.inParts(req, "Test") { raw to true }
        assertTrue(req.visionTruncated)
    }
}
