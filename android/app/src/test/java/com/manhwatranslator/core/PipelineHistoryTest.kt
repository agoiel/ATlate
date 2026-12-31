package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PipelineHistoryTest {
    @Test
    fun rememberHistoryDeduplicatesSameSourceAndMovesLatestToEnd() {
        val history = ArrayDeque<Pair<String, String>>()
        Pipeline.rememberHistory(history, "Earlier", "Ранее")
        Pipeline.rememberHistory(history, "Hello", "Привет #1")
        Pipeline.rememberHistory(history, "Other", "Другое")
        Pipeline.rememberHistory(history, "Hello", "Привет #2")
        Pipeline.rememberHistory(history, "Hello", "Привет #3")

        assertEquals(
            listOf("Earlier" to "Ранее", "Other" to "Другое", "Hello" to "Привет #3"),
            history.toList(),
        )
    }

    @Test
    fun rememberHistoryRespectsMaxSizeLimit() {
        val history = ArrayDeque<Pair<String, String>>()
        for (i in 1..6) {
            Pipeline.rememberHistory(history, "src$i", "tr$i", maxSize = 3)
        }
        assertEquals(
            listOf("src4" to "tr4", "src5" to "tr5", "src6" to "tr6"),
            history.toList(),
        )
    }

    @Test
    fun historyForRequestExcludesRetranslatedSourcesAndKeepsFullWindow() {
        val history = ArrayDeque(
            listOf(
                "Line 1" to "Строка 1",
                "Line 2" to "Строка 2",
                "Line 3" to "Строка 3",
                "Target" to "Старый перевод",
            ),
        )

        val normal = Pipeline.historyForRequest(history, limit = 2)
        assertEquals(listOf("Line 3" to "Строка 3", "Target" to "Старый перевод"), normal)

        val forced = Pipeline.historyForRequest(history, limit = 2, excludeSrcs = setOf("Target"))
        assertEquals(listOf("Line 2" to "Строка 2", "Line 3" to "Строка 3"), forced)

        assertTrue(Pipeline.historyForRequest(history, limit = 0).isEmpty())
    }

    @Test
    fun cacheKeyInvalidatesOnModelScreenAndMatchedGlossaryOnly() {
        val gBase = Glossary(
            name = "G",
            entries = listOf(
                GlossaryEntry("강진우", "Кан Чину"),
                GlossaryEntry("길드", "Гильдия"),
            ),
        )
        val gWithUnrelated = Glossary(
            name = "G",
            entries = listOf(
                GlossaryEntry("강진우", "Кан Чину"),
                GlossaryEntry("길드", "Гильдия"),
                GlossaryEntry("마왕", "Владыка демонов"),
            ),
        )
        val gEditedMatch = Glossary(
            name = "G",
            entries = listOf(
                GlossaryEntry("강진우", "Кан Джину"),
                GlossaryEntry("길드", "Гильдия"),
            ),
        )

        val kBase = Pipeline.cacheKey("ko", "ru", "gemini", "gemini-a", "강진우가 왔다", gBase, screen = false)
        val kUnrelated = Pipeline.cacheKey("ko", "ru", "gemini", "gemini-a", "강진우가 왔다", gWithUnrelated, screen = false)
        val kEdited = Pipeline.cacheKey("ko", "ru", "gemini", "gemini-a", "강진우가 왔다", gEditedMatch, screen = false)
        val kModel = Pipeline.cacheKey("ko", "ru", "gemini", "gemini-b", "강진우가 왔다", gBase, screen = false)
        val kScreen = Pipeline.cacheKey("ko", "ru", "gemini", "gemini-a", "강진우가 왔다", gBase, screen = true)

        assertEquals(kBase, kUnrelated)
        assertNotEquals(kBase, kEdited)
        assertNotEquals(kBase, kModel)
        assertNotEquals(kBase, kScreen)
    }
}
