package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdatesTest {
    @Test
    fun parseNormalizesVersions() {
        assertEquals(listOf(0, 7, 0, 0), Updates.parse("v0.7.0"))
        assertEquals(listOf(1, 2, 3, 4), Updates.parse("1.2.3.4"))
        assertEquals(listOf(0, 0, 0, 0), Updates.parse("invalid"))
    }

    @Test
    fun isNewerComparesSemverCorrectly() {
        assertTrue(Updates.isNewer("0.7.1", "0.7.0"))
        assertTrue(Updates.isNewer("v1.0.0", "0.9.9"))
        assertFalse(Updates.isNewer("0.7.0", "0.7.0"))
        assertFalse(Updates.isNewer("0.6.9", "0.7.0"))
        assertFalse(Updates.isNewer("invalid", "0.7.0"))
    }

    @Test
    fun parseReleasePrefersApkAndValidatesGithubHost() {
        val json = """
            {
              "tag_name": "v0.8.0",
              "draft": false,
              "prerelease": false,
              "html_url": "https://github.com/agoiel/ATlate/releases/tag/v0.8.0",
              "assets": [
                {"name": "ATlate.apk", "browser_download_url": "https://github.com/agoiel/ATlate/releases/download/v0.8.0/ATlate.apk"}
              ]
            }
        """.trimIndent()
        val rel = Updates.parseRelease(json)
        assertNotNull(rel)
        assertEquals("0.8.0", rel!!.version)
        assertEquals("https://github.com/agoiel/ATlate/releases/download/v0.8.0/ATlate.apk", rel.url)
    }

    @Test
    fun parseReleaseRejectsUntrustedUrlAndDrafts() {
        val untrusted = """
            {
              "tag_name": "v0.8.0",
              "html_url": "https://evil.example/ATlate.apk",
              "assets": [
                {"name": "ATlate.apk", "browser_download_url": "https://evil.example/ATlate.apk"}
              ]
            }
        """.trimIndent()
        val rel = Updates.parseRelease(untrusted)
        assertNotNull(rel)
        assertEquals(Updates.PAGE, rel!!.url)

        val draft = """{"tag_name": "v0.8.0", "draft": true}"""
        val pre = """{"tag_name": "v0.8.0-rc1", "prerelease": true}"""
        assertNull(Updates.parseRelease(draft))
        assertNull(Updates.parseRelease(pre))
    }
}
