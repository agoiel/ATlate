package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class HistoryTest {
    @Test
    fun addLoadSearchAndExportCsv() {
        val tmp = File.createTempFile("atlate_hist_", ".jsonl")
        tmp.delete()
        try {
            val b1 = Bubble(Box(0f, 0f, 100f, 40f), emptyList(), "안녕").apply {
                translation = "Привет, \"мир\""
                lang = "ko"
            }
            val b2 = Bubble(Box(0f, 50f, 100f, 40f), emptyList(), "가자").apply {
                translation = "Пошли"
                lang = "ko"
            }
            val added = History.add(tmp, PageResult(listOf(b1, b2)), "ko", "ru", "gemini", "Solo")
            assertEquals(2, added)

            // Оборванная строка в файле не ломает загрузку
            tmp.appendText("{broken json\n")

            val loaded = History.load(tmp)
            assertEquals(2, loaded.size)
            assertEquals("Solo", loaded[0].title)
            assertEquals("Привет, \"мир\"", loaded[0].translation)

            assertEquals(1, History.search(loaded, "пошли").size)
            assertEquals(2, History.search(loaded, "solo").size)

            val csv = History.toCsv(loaded)
            assertTrue(csv.contains("\"Привет, \"\"мир\"\"\""))
            assertTrue(History.toText(loaded).contains("안녕\nПривет, \"мир\""))
        } finally {
            tmp.delete()
        }
    }
}
