package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import javax.crypto.KeyGenerator

class SecurityTest {

    @Test
    fun isLocalHostAcceptsLoopbackAndPrivateLanOnly() {
        assertTrue(Http.isLocalHost("localhost"))
        assertTrue(Http.isLocalHost("127.0.0.1"))
        assertTrue(Http.isLocalHost("::1"))
        assertTrue(Http.isLocalHost("10.0.0.5"))
        assertTrue(Http.isLocalHost("192.168.1.42"))
        assertTrue(Http.isLocalHost("172.16.0.1"))
        assertTrue(Http.isLocalHost("172.31.255.254"))
        assertTrue(Http.isLocalHost("169.254.1.2"))
        assertTrue(Http.isLocalHost("desktop.local"))

        assertFalse(Http.isLocalHost("api.openai.com"))
        assertFalse(Http.isLocalHost("172.32.0.1"))
        assertFalse(Http.isLocalHost("8.8.8.8"))
        assertFalse(Http.isLocalHost("example.com"))
        assertFalse(Http.isLocalHost(""))
    }

    @Test
    fun checkUrlSecurityBlocksExternalHttpEspeciallyWithApiKey() {
        // Внешний HTTPS и локальный HTTP разрешены
        Http.checkUrlSecurity("https://api.openai.com/v1/chat/completions", mapOf("Authorization" to "Bearer sk-123"))
        Http.checkUrlSecurity("http://localhost:11434/v1/chat/completions", mapOf("Authorization" to "Bearer local"))
        Http.checkUrlSecurity("http://192.168.1.10:1234/v1/chat/completions")

        // Внешний HTTP с API-ключом должен блокироваться
        try {
            Http.checkUrlSecurity("http://api.openai.com/v1/chat/completions", mapOf("Authorization" to "Bearer sk-123"))
            fail("Expected TranslateException for external http with API key")
        } catch (e: TranslateException) {
            assertTrue(e.message.orEmpty().contains("https://"))
        }

        // Внешний HTTP без ключа тоже должен блокироваться
        try {
            Http.checkUrlSecurity("http://example.com/api")
            fail("Expected TranslateException for external http")
        } catch (e: TranslateException) {
            assertTrue(e.message.orEmpty().contains("https://"))
        }
    }

    @Test
    fun secretStoreAesGcmRoundTripAndLegacyPlaintext() {
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val secret = "sk-test-api-key-987654321"
        val enc = SecretStore.encryptWithKey(key, secret)
        assertTrue(enc.startsWith(SecretStore.PREFIX))
        assertFalse(enc.contains(secret))
        assertNotEquals(enc, SecretStore.encryptWithKey(key, secret)) // случайный IV каждый раз
        assertEquals(secret, SecretStore.decryptWithKey(key, enc))

        // Старый открытый ключ без префикса возвращается как есть
        assertEquals("legacy-plain-key", SecretStore.decryptWithKey(key, "legacy-plain-key"))

        // Испорченный шифротекст не расшифровывается
        val rawBlob = java.util.Base64.getDecoder().decode(enc.removePrefix(SecretStore.PREFIX))
        rawBlob[rawBlob.lastIndex] = (rawBlob[rawBlob.lastIndex].toInt() xor 0xFF).toByte()
        val tampered = SecretStore.PREFIX + java.util.Base64.getEncoder().encodeToString(rawBlob)
        var failed = false
        try {
            SecretStore.decryptWithKey(key, tampered)
        } catch (_: Exception) {
            failed = true
        }
        assertTrue(failed)
    }
}
