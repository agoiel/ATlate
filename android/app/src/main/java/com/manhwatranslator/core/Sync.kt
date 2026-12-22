package com.manhwatranslator.core

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLDecoder

/**
 * Двусторонняя синхронизация пользовательских глоссариев, словарика и профилей тайтлов (ПК ↔ Android).
 * Формат пакета полностью совместим с ``desktop/app/sync.py`` (``atlate-sync``, версия 1).
 */
object Sync {
    const val FORMAT = "atlate-sync"
    const val VERSION = 1

    private val BUNDLED_GLOSSARIES = setOf(
        "universal_ko.json", "universal_en.json", "example_ko.json", "game_ru_en.json"
    )
    private val HANGUL = Regex("[\\uAC00-\\uD7AF]")
    private val JOSA = listOf(
        "에게서", "께서는", "이랑", "에게", "에서", "한테", "께서", "이나", "이야",
        "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "만", "랑", "아", "야"
    )

    data class SyncStats(
        val glossariesAdded: Int = 0,
        val glossaryEntriesAdded: Int = 0,
        val vocabAdded: Int = 0,
        val titlesAdded: Int = 0,
        val titleLinesAdded: Int = 0,
    ) {
        val totalAdded: Int
            get() = glossariesAdded + glossaryEntriesAdded + vocabAdded + titlesAdded + titleLinesAdded
    }

    data class Endpoint(val host: String, val port: Int, val token: String)

    private fun normTs(raw: Long): Long = when {
        raw <= 0L -> 0L
        raw > 10_000_000_000L -> raw / 1000L
        else -> raw
    }

    private fun safeGlossaryFile(name: String): String {
        val raw = name.trim()
        if (raw.isEmpty() || raw.contains('/') || raw.contains('\\') || raw.contains("..")) return ""
        val withExt = if (raw.endsWith(".json")) raw else "$raw.json"
        if (withExt == ".json" || withExt == "..json") return ""
        if (withExt in BUNDLED_GLOSSARIES) return ""
        return withExt
    }

    private fun safeTitleId(id: String): String =
        id.trim().replace(Regex("[^A-Za-z0-9_\\-]"), "").take(32)

    private fun glossaryKey(text: String): String {
        val k = text.replace(Regex("\\s+"), "").lowercase().trim('"', '\'', '«', '»', '“', '”', '‘', '’', '(', ')', '[', ']', '「', '」', '『', '』')
        if (k.isNotEmpty() && HANGUL.matches(k.last().toString())) {
            for (j in JOSA) {
                if (k.endsWith(j) && k.length - j.length >= 2) return k.dropLast(j.length)
            }
        }
        return k
    }

    fun validateBundle(obj: JSONObject) {
        if (obj.optString("format") != FORMAT) {
            throw IllegalArgumentException("Invalid sync bundle: unexpected format")
        }
        val ver = obj.optInt("version", 0)
        if (ver < 1 || ver > VERSION) {
            throw IllegalArgumentException("Unsupported sync bundle version: $ver")
        }
    }

    /** Разобрать QR-ссылку вида ``atlate-sync://192.168.1.5:54321?t=TOKEN``. */
    fun parseSyncUri(uri: String): Endpoint {
        val u = URI(uri.trim())
        if (u.scheme != "atlate-sync" || u.host.isNullOrBlank() || u.port <= 0) {
            throw IllegalArgumentException("Invalid sync URI")
        }
        val query = u.rawQuery.orEmpty()
        var token = ""
        for (part in query.split('&')) {
            val idx = part.indexOf('=')
            if (idx > 0 && part.substring(0, idx) == "t") {
                token = URLDecoder.decode(part.substring(idx + 1), "UTF-8").trim()
            }
        }
        if (token.isEmpty()) throw IllegalArgumentException("Missing sync token")
        return Endpoint(u.host, u.port, token)
    }

    /** Собрать локальные пользовательские глоссарии, словарик и тайтлы в единый JSON-пакет. */
    fun exportBundle(ctx: Context): JSONObject {
        val glossaries = JSONObject()
        for (file in GlossaryStore.list(ctx)) {
            if (file in BUNDLED_GLOSSARIES) continue
            val g = GlossaryStore.load(ctx, file) ?: continue
            val entries = JSONArray()
            for (e in g.entries) {
                if (e.source.isBlank()) continue
                val eo = JSONObject().put("source", e.source).put("target", e.target).put("note", e.note)
                if (e.auto) eo.put("auto", true)
                entries.put(eo)
            }
            glossaries.put(file, JSONObject()
                .put("name", g.name.ifBlank { file.removeSuffix(".json") })
                .put("source_lang", g.sourceLang)
                .put("target_lang", g.targetLang)
                .put("auto", g.auto)
                .put("entries", entries))
        }

        val vocabArr = JSONArray()
        for (e in Vocabulary.load(ctx)) {
            if (e.word.isBlank()) continue
            vocabArr.put(JSONObject()
                .put("word", e.word).put("translation", e.translation).put("note", e.note)
                .put("lang", e.lang).put("tgt", e.tgt)
                .put("context", e.context).put("context_tr", e.contextTr)
                .put("title", e.title).put("added", normTs(e.added)))
        }

        val titlesArr = JSONArray()
        for (info in TitleStore.list(ctx)) {
            val t = TitleStore.load(ctx, info.id) ?: continue
            val hist = JSONArray()
            for ((o, trText) in t.history) hist.put(JSONArray().put(o).put(trText))
            val cache = JSONObject()
            for ((k, v) in t.cache) cache.put(k, v)
            titlesArr.put(JSONObject()
                .put("id", safeTitleId(t.id).ifEmpty { info.id })
                .put("name", t.name)
                .put("glossary", t.glossary)
                .put("updated", normTs(t.updated))
                .put("history", hist)
                .put("cache", cache))
        }

        return JSONObject()
            .put("format", FORMAT)
            .put("version", VERSION)
            .put("exported_at", System.currentTimeMillis() / 1000L)
            .put("device", "android")
            .put("glossaries", glossaries)
            .put("vocabulary", vocabArr)
            .put("titles", titlesArr)
    }

    private fun mergeGlossaryEntries(local: JSONArray, remote: JSONArray): Pair<JSONArray, Int> {
        val merged = ArrayList<JSONObject>()
        val byKey = HashMap<String, Int>()

        fun ingest(arr: JSONArray, isRemote: Boolean): Int {
            var added = 0
            for (i in 0 until arr.length()) {
                val it = arr.optJSONObject(i) ?: continue
                val src = it.optString("source").trim()
                if (src.isEmpty()) continue
                val tgt = it.optString("target").trim()
                val note = it.optString("note").trim()
                val auto = it.optBoolean("auto", false)
                val key = glossaryKey(src).ifEmpty { src.lowercase() }
                val idx = byKey[key]
                if (idx == null) {
                    val eo = JSONObject().put("source", src).put("target", tgt).put("note", note)
                    if (auto) eo.put("auto", true)
                    byKey[key] = merged.size
                    merged.add(eo)
                    if (isRemote) added++
                } else {
                    val cur = merged[idx]
                    val curAuto = cur.optBoolean("auto", false)
                    if (curAuto && !auto && tgt.isNotEmpty()) {
                        cur.put("source", src).put("target", tgt)
                        cur.remove("auto")
                        if (note.isNotEmpty()) cur.put("note", note)
                    } else {
                        if (cur.optString("target").isBlank() && tgt.isNotEmpty()) cur.put("target", tgt)
                        if (cur.optString("note").isBlank() && note.isNotEmpty()) cur.put("note", note)
                    }
                }
            }
            return added
        }

        ingest(local, false)
        val added = ingest(remote, true)
        val out = JSONArray()
        for (o in merged) out.put(o)
        return out to added
    }

    private fun mergeVocab(local: JSONArray, remote: JSONArray): Pair<JSONArray, Int> {
        val byKey = LinkedHashMap<String, JSONObject>()

        fun norm(o: JSONObject?): JSONObject? {
            if (o == null) return null
            val word = o.optString("word").trim()
            if (word.isEmpty()) return null
            return JSONObject()
                .put("word", word)
                .put("translation", o.optString("translation").trim())
                .put("note", o.optString("note").trim())
                .put("lang", o.optString("lang").trim())
                .put("tgt", o.optString("tgt").trim())
                .put("context", o.optString("context").trim())
                .put("context_tr", o.optString("context_tr").trim())
                .put("title", o.optString("title").trim())
                .put("added", normTs(o.optLong("added")))
        }

        for (i in 0 until local.length()) {
            val e = norm(local.optJSONObject(i)) ?: continue
            val k = e.optString("lang").substringBefore('-') + "|" + e.optString("word").lowercase()
            if (!byKey.containsKey(k)) byKey[k] = e
        }
        var added = 0
        val fields = listOf("translation", "note", "context", "context_tr", "title", "tgt")
        for (i in 0 until remote.length()) {
            val e = norm(remote.optJSONObject(i)) ?: continue
            val k = e.optString("lang").substringBefore('-') + "|" + e.optString("word").lowercase()
            val cur = byKey[k]
            if (cur == null) {
                byKey[k] = e
                added++
            } else {
                val newer = e.optLong("added") > cur.optLong("added")
                for (f in fields) {
                    val v = e.optString(f)
                    if (v.isNotEmpty() && (cur.optString(f).isBlank() || newer)) {
                        cur.put(f, v)
                    }
                }
                if (e.optLong("added") > cur.optLong("added")) cur.put("added", e.optLong("added"))
            }
        }
        val sorted = byKey.values.sortedByDescending { it.optLong("added") }
        val out = JSONArray()
        for (o in sorted) out.put(o)
        return out to added
    }

    private fun mergeTitles(local: JSONArray, remote: JSONArray): Triple<JSONArray, Int, Int> {
        val merged = ArrayList<JSONObject>()
        val byId = HashMap<String, Int>()
        val byName = HashMap<String, Int>()

        fun norm(o: JSONObject?): JSONObject? {
            if (o == null) return null
            var tid = safeTitleId(o.optString("id"))
            val name = o.optString("name").trim()
            if (tid.isEmpty() && name.isEmpty()) return null
            if (tid.isEmpty()) tid = name.lowercase().replace(Regex("[^a-z0-9]+"), "_").trim('_').take(16).ifEmpty { "title" }
            val hist = JSONArray()
            val rawH = o.optJSONArray("history") ?: JSONArray()
            val startH = (rawH.length() - Title.MAX_HISTORY).coerceAtLeast(0)
            for (i in startH until rawH.length()) {
                val p = rawH.optJSONArray(i) ?: continue
                if (p.length() >= 2) {
                    val a = p.optString(0)
                    val b = p.optString(1)
                    if (a.isNotEmpty() || b.isNotEmpty()) hist.put(JSONArray().put(a).put(b))
                }
            }
            val cache = JSONObject()
            val rawC = o.optJSONObject("cache")
            if (rawC != null) {
                val keys = rawC.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    cache.put(k, rawC.optString(k))
                }
            }
            return JSONObject()
                .put("id", tid)
                .put("name", name.ifEmpty { tid })
                .put("glossary", o.optString("glossary").trim())
                .put("updated", normTs(o.optLong("updated")))
                .put("history", hist)
                .put("cache", cache)
        }

        for (i in 0 until local.length()) {
            val t = norm(local.optJSONObject(i)) ?: continue
            val idx = merged.size
            merged.add(t)
            byId[t.getString("id")] = idx
            val nm = t.optString("name").lowercase()
            if (nm.isNotEmpty()) byName[nm] = idx
        }

        var titlesAdded = 0
        var linesAdded = 0
        for (i in 0 until remote.length()) {
            val t = norm(remote.optJSONObject(i)) ?: continue
            val tid = t.getString("id")
            val nm = t.optString("name").lowercase()
            val idx = byId[tid] ?: if (nm.isNotEmpty()) byName[nm] else null
            if (idx == null) {
                val newIdx = merged.size
                merged.add(t)
                byId[tid] = newIdx
                if (nm.isNotEmpty()) byName[nm] = newIdx
                titlesAdded++
                linesAdded += t.getJSONArray("history").length()
            } else {
                val cur = merged[idx]
                val newer = t.optLong("updated") > cur.optLong("updated")
                if ((newer && t.optString("name").isNotEmpty()) || cur.optString("name").isBlank()) {
                    cur.put("name", t.optString("name"))
                }
                if ((newer && t.optString("glossary").isNotEmpty()) || cur.optString("glossary").isBlank()) {
                    cur.put("glossary", t.optString("glossary"))
                }
                if (t.optLong("updated") > cur.optLong("updated")) cur.put("updated", t.optLong("updated"))

                val curH = cur.getJSONArray("history")
                val seen = HashSet<Pair<String, String>>()
                val listH = ArrayList<Pair<String, String>>()
                for (j in 0 until curH.length()) {
                    val p = curH.getJSONArray(j)
                    val pair = p.optString(0) to p.optString(1)
                    seen.add(pair); listH.add(pair)
                }
                val before = listH.size
                val remH = t.getJSONArray("history")
                for (j in 0 until remH.length()) {
                    val p = remH.getJSONArray(j)
                    val pair = p.optString(0) to p.optString(1)
                    if (seen.add(pair)) listH.add(pair)
                }
                linesAdded += (listH.size - before).coerceAtLeast(0)
                val trimmedH = JSONArray()
                for ((a, b) in listH.takeLast(Title.MAX_HISTORY)) trimmedH.put(JSONArray().put(a).put(b))
                cur.put("history", trimmedH)

                val curC = cur.getJSONObject("cache")
                val remC = t.getJSONObject("cache")
                val keys = remC.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    if (!curC.has(k) || newer) curC.put(k, remC.optString(k))
                }
            }
        }
        val sorted = merged.sortedByDescending { it.optLong("updated") }
        val out = JSONArray()
        for (o in sorted) out.put(o)
        return Triple(out, titlesAdded, linesAdded)
    }

    /** Двустороннее умное слияние локального и удалённого пакетов. */
    fun mergeBundles(local: JSONObject, remote: JSONObject): Pair<JSONObject, SyncStats> {
        validateBundle(local)
        validateBundle(remote)

        val mergedGloss = JSONObject()
        val localG = local.optJSONObject("glossaries") ?: JSONObject()
        val remoteG = remote.optJSONObject("glossaries") ?: JSONObject()
        var glossAdded = 0
        var entriesAdded = 0

        val lKeys = localG.keys()
        while (lKeys.hasNext()) {
            val rawName = lKeys.next()
            val safe = safeGlossaryFile(rawName)
            val g = localG.optJSONObject(rawName)
            if (safe.isEmpty() || g == null) continue
            val (entries, _) = mergeGlossaryEntries(g.optJSONArray("entries") ?: JSONArray(), JSONArray())
            mergedGloss.put(safe, JSONObject()
                .put("name", g.optString("name").ifBlank { safe.removeSuffix(".json") })
                .put("source_lang", g.optString("source_lang"))
                .put("target_lang", g.optString("target_lang"))
                .put("auto", g.optBoolean("auto", false))
                .put("entries", entries))
        }

        val rKeys = remoteG.keys()
        while (rKeys.hasNext()) {
            val rawName = rKeys.next()
            val safe = safeGlossaryFile(rawName)
            val g = remoteG.optJSONObject(rawName)
            if (safe.isEmpty() || g == null) continue
            val rEntries = g.optJSONArray("entries") ?: JSONArray()
            if (!mergedGloss.has(safe)) {
                val (entries, _) = mergeGlossaryEntries(JSONArray(), rEntries)
                mergedGloss.put(safe, JSONObject()
                    .put("name", g.optString("name").ifBlank { safe.removeSuffix(".json") })
                    .put("source_lang", g.optString("source_lang"))
                    .put("target_lang", g.optString("target_lang"))
                    .put("auto", g.optBoolean("auto", false))
                    .put("entries", entries))
                glossAdded++
                entriesAdded += entries.length()
            } else {
                val cur = mergedGloss.getJSONObject(safe)
                val (entries, added) = mergeGlossaryEntries(cur.getJSONArray("entries"), rEntries)
                cur.put("entries", entries)
                if (cur.optString("source_lang").isBlank() && g.optString("source_lang").isNotBlank()) {
                    cur.put("source_lang", g.optString("source_lang"))
                }
                if (cur.optString("target_lang").isBlank() && g.optString("target_lang").isNotBlank()) {
                    cur.put("target_lang", g.optString("target_lang"))
                }
                if (g.optBoolean("auto", false)) cur.put("auto", true)
                entriesAdded += added
            }
        }

        val (mergedVocab, vocabAdded) = mergeVocab(
            local.optJSONArray("vocabulary") ?: JSONArray(),
            remote.optJSONArray("vocabulary") ?: JSONArray(),
        )
        val (mergedTitles, titlesAdded, titleLinesAdded) = mergeTitles(
            local.optJSONArray("titles") ?: JSONArray(),
            remote.optJSONArray("titles") ?: JSONArray(),
        )

        val out = JSONObject()
            .put("format", FORMAT)
            .put("version", VERSION)
            .put("exported_at", System.currentTimeMillis() / 1000L)
            .put("device", local.optString("device", "android"))
            .put("glossaries", mergedGloss)
            .put("vocabulary", mergedVocab)
            .put("titles", mergedTitles)

        return out to SyncStats(glossAdded, entriesAdded, vocabAdded, titlesAdded, titleLinesAdded)
    }

    /** Применить входящий пакет (слить с локальными данными и сохранить на диск). */
    @Synchronized
    fun applyBundle(ctx: Context, remote: JSONObject): Pair<JSONObject, SyncStats> {
        val local = exportBundle(ctx)
        val (merged, stats) = mergeBundles(local, remote)

        val glossObj = merged.getJSONObject("glossaries")
        val gKeys = glossObj.keys()
        while (gKeys.hasNext()) {
            val file = gKeys.next()
            val safe = safeGlossaryFile(file)
            if (safe.isEmpty()) continue
            val g = glossObj.getJSONObject(file)
            val arr = g.getJSONArray("entries")
            val list = ArrayList<GlossaryEntry>()
            for (i in 0 until arr.length()) {
                val e = arr.getJSONObject(i)
                list.add(GlossaryEntry(e.optString("source"), e.optString("target"), e.optString("note"), e.optBoolean("auto", false)))
            }
            GlossaryStore.save(ctx, safe, Glossary(
                name = g.optString("name", safe.removeSuffix(".json")),
                sourceLang = g.optString("source_lang"),
                entries = list,
                auto = g.optBoolean("auto", false),
                targetLang = g.optString("target_lang"),
            ))
        }

        val vArr = merged.getJSONArray("vocabulary")
        val vList = ArrayList<Vocabulary.Entry>()
        for (i in 0 until vArr.length()) {
            val e = vArr.getJSONObject(i)
            vList.add(Vocabulary.Entry(
                word = e.optString("word"),
                translation = e.optString("translation"),
                note = e.optString("note"),
                lang = e.optString("lang"),
                tgt = e.optString("tgt"),
                context = e.optString("context"),
                contextTr = e.optString("context_tr"),
                title = e.optString("title"),
                added = normTs(e.optLong("added")),
            ))
        }
        Vocabulary.save(ctx, vList)

        val tArr = merged.getJSONArray("titles")
        synchronized(TitleStore.lock) {
            for (i in 0 until tArr.length()) {
                val td = tArr.getJSONObject(i)
                val tid = safeTitleId(td.optString("id"))
                if (tid.isEmpty()) continue
                val existing = TitleStore.load(ctx, tid)
                val hist = ArrayDeque<Pair<String, String>>()
                val hArr = td.optJSONArray("history") ?: JSONArray()
                for (j in 0 until hArr.length()) {
                    val p = hArr.optJSONArray(j) ?: continue
                    if (p.length() >= 2) hist.addLast(p.optString(0) to p.optString(1))
                }
                val cache = LinkedHashMap<String, String>()
                val cObj = td.optJSONObject("cache")
                if (cObj != null) {
                    val ck = cObj.keys()
                    while (ck.hasNext()) {
                        val k = ck.next()
                        cache[k] = cObj.optString(k)
                    }
                }
                val title = Title(
                    id = tid,
                    name = td.optString("name", tid),
                    glossary = td.optString("glossary"),
                    history = hist,
                    cache = cache,
                    updated = normTs(td.optLong("updated")) * 1000L,
                )
                // Сохраняем локальный профиль экрана телефона (координаты области чтения)
                title.profile = existing?.profile
                TitleStore.save(ctx, title)
            }
        }

        return merged to stats
    }

    /** Выполнить двустороннюю синхронизацию по локальному Wi-Fi с сервером ПК. */
    fun syncOverWifi(ctx: Context, host: String, port: Int, token: String = "", pin: String = ""): SyncStats {
        if (!Http.isLocalHost(host)) {
            throw TranslateException(tr("Синхронизация по Wi-Fi разрешена только в локальной сети."))
        }
        val local = exportBundle(ctx)
        val conn = URL("http://$host:$port/sync").openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 10_000
            conn.readTimeout = 30_000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            if (token.isNotBlank()) conn.setRequestProperty("Authorization", "Bearer ${token.trim()}")
            if (pin.isNotBlank()) conn.setRequestProperty("X-Sync-Pin", pin.trim())
            conn.outputStream.use { it.write(local.toString().toByteArray(Charsets.UTF_8)) }

            val code = conn.responseCode
            val stream = if (code < 400) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code == 401) throw IllegalStateException(tr("Неверный код или устаревший QR-код — откройте окно синхронизации на ПК заново"))
            if (code == 429) throw IllegalStateException(tr("Слишком много неверных попыток ввода кода — откройте окно синхронизации на ПК заново"))
            if (code >= 400) throw IllegalStateException(trf("Ошибка синхронизации (%s)", code))
            val resp = JSONObject(text)
            val bundle = resp.getJSONObject("bundle")
            val (_, stats) = applyBundle(ctx, bundle)
            return stats
        } finally {
            conn.disconnect()
        }
    }
}
