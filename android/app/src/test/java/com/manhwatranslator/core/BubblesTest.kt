package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BubblesTest {
    @Test
    fun groupsNearbyLinesAndSeparatesDistantBubbles() {
        val lines = listOf(
            TextLine(Box(100f, 100f, 120f, 24f), "Hello"),
            TextLine(Box(104f, 128f, 115f, 24f), "world"),
            TextLine(Box(100f, 350f, 140f, 24f), "Second bubble"),
            TextLine(Box(400f, 100f, 30f, 24f), "!?"),
        )
        val bubbles = Bubbles.group(lines, img = null, p = Bubbles.Params(joiner = " ", rtl = false))
        assertEquals(3, bubbles.size)
        assertEquals("Hello world", bubbles[0].text)
        assertTrue(bubbles[0].translatable)
        // Знаки препинания без букв помечаются skipReason
        val punct = bubbles.first { it.text == "!?" }
        assertFalse(punct.translatable)
        assertEquals("Second bubble", bubbles.last().text)
    }

    @Test
    fun readingOrderSupportsLtrAndRtl() {
        val left = Bubble(Box(50f, 100f, 100f, 40f), emptyList(), "Left")
        val right = Bubble(Box(300f, 104f, 100f, 40f), emptyList(), "Right")
        val bottom = Bubble(Box(150f, 260f, 100f, 40f), emptyList(), "Bottom")

        val ltr = Bubbles.readingOrder(listOf(bottom, right, left), rtl = false)
        assertEquals(listOf("Left", "Right", "Bottom"), ltr.map { it.text })

        val rtl = Bubbles.readingOrder(listOf(bottom, left, right), rtl = true)
        assertEquals(listOf("Right", "Left", "Bottom"), rtl.map { it.text })
    }

    @Test
    fun wordsOfSplitsLineProportionallyWhenWordsMissing() {
        val line = TextLine(Box(10f, 20f, 100f, 20f), "one two")
        val words = wordsOf(line)
        assertEquals(listOf("one", "two"), words.map { it.text })
        assertTrue(words[0].box.x < words[1].box.x)
    }
}
