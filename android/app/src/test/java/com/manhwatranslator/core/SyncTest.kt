package com.manhwatranslator.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class SyncTest {
    @Test
    fun parseSyncUriExtractsHostPortAndToken() {
        val ep = Sync.parseSyncUri("atlate-sync://192.168.1.15:54321?t=secretToken_123")
        assertEquals("192.168.1.15", ep.host)
        assertEquals(54321, ep.port)
        assertEquals("secretToken_123", ep.token)

        for (bad in listOf("http://192.168.1.15:54321?t=abc", "atlate-sync://192.168.1.15:54321", "not-a-uri")) {
            try {
                Sync.parseSyncUri(bad)
                fail("Expected IllegalArgumentException for $bad")
            } catch (_: Exception) {
                // ok
            }
        }
    }

    @Test
    fun mergeBundlesHandlesGlossariesVocabAndTitlesWithoutDataLoss() {
        val local = JSONObject("""
            {
              "format": "atlate-sync",
              "version": 1,
              "exported_at": 1700000100,
              "device": "android",
              "glossaries": {
                "solo.json": {
                  "name": "Solo", "source_lang": "ko", "target_lang": "ru", "auto": true,
                  "entries": [
                    {"source": "강진우", "target": "Кан Чину", "note": "", "auto": true},
                    {"source": "헌터", "target": "охотник", "note": "класс"}
                  ]
                }
              },
              "vocabulary": [
                {"word": "hunter", "translation": "охотник", "note": "", "lang": "en", "tgt": "ru",
                 "context": "I am a hunter.", "context_tr": "Я охотник.", "title": "Solo", "added": 1000}
              ],
              "titles": [
                {"id": "t1", "name": "Solo", "glossary": "solo.json", "updated": 1700000100000,
                 "history": [["안녕", "Привет"]], "cache": {"k1": "v1"}}
              ]
            }
        """.trimIndent())

        val remote = JSONObject("""
            {
              "format": "atlate-sync",
              "version": 1,
              "exported_at": 1700000200,
              "device": "desktop",
              "glossaries": {
                "solo.json": {
                  "name": "Solo", "source_lang": "ko", "target_lang": "ru", "auto": true,
                  "entries": [
                    {"source": "강진우", "target": "Кан Джину", "note": "ГГ, м"},
                    {"source": "던전", "target": "подземелье", "note": ""}
                  ]
                },
                "universal_ko.json": {"name": "Universal", "entries": [{"source": "x", "target": "y"}]},
                "../evil.json": {"name": "Evil", "entries": [{"source": "x", "target": "y"}]},
                "new_manga.json": {
                  "name": "New Manga", "source_lang": "ja", "target_lang": "ru",
                  "entries": [{"source": "魔王", "target": "Владыка демонов", "note": ""}]
                }
              },
              "vocabulary": [
                {"word": "Hunter", "translation": "охотник", "note": "[ˈhʌntə]", "lang": "en", "tgt": "ru",
                 "context": "", "context_tr": "", "title": "", "added": 2000},
                {"word": "gate", "translation": "врата", "note": "", "lang": "en", "tgt": "ru",
                 "context": "", "context_tr": "", "title": "Solo", "added": 1500}
              ],
              "titles": [
                {"id": "t_pc", "name": "solo", "glossary": "solo.json", "updated": 1700000200,
                 "history": [["안녕", "Привет"], ["가자", "Пошли"]], "cache": {"k2": "v2"}}
              ]
            }
        """.trimIndent())

        val (merged, stats) = Sync.mergeBundles(local, remote)
        val gloss = merged.getJSONObject("glossaries")
        assertTrue(gloss.has("solo.json"))
        assertTrue(gloss.has("new_manga.json"))
        assertFalse(gloss.has("universal_ko.json"))
        assertFalse(gloss.has("evil.json"))

        val soloEntries = gloss.getJSONObject("solo.json").getJSONArray("entries")
        assertEquals(3, soloEntries.length())
        val first = soloEntries.getJSONObject(0)
        assertEquals("Кан Джину", first.getString("target"))
        assertEquals("ГГ, м", first.getString("note"))
        assertFalse(first.optBoolean("auto", false))

        val vocab = merged.getJSONArray("vocabulary")
        assertEquals(2, vocab.length())
        assertEquals("hunter", vocab.getJSONObject(0).getString("word").lowercase())
        assertEquals("[ˈhʌntə]", vocab.getJSONObject(0).getString("note"))
        assertEquals("I am a hunter.", vocab.getJSONObject(0).getString("context"))

        val titles = merged.getJSONArray("titles")
        assertEquals(1, titles.length())
        val t0 = titles.getJSONObject(0)
        assertEquals(2, t0.getJSONArray("history").length())
        assertEquals(1700000200L, t0.getLong("updated"))
        assertTrue(t0.getJSONObject("cache").has("k1"))
        assertTrue(t0.getJSONObject("cache").has("k2"))

        assertEquals(1, stats.glossariesAdded)
        assertEquals(1, stats.vocabAdded)
        assertEquals(1, stats.titleLinesAdded)
    }
}
