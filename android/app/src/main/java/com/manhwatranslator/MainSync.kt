package com.manhwatranslator

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Handler
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import com.manhwatranslator.core.Sync
import com.manhwatranslator.core.tr
import com.manhwatranslator.core.trf
import org.json.JSONObject
import kotlin.concurrent.thread

/** UI и фоновая логика синхронизации ПК ↔ Android (Wi-Fi QR/PIN и файлы .atlate.json). */
class MainSync(
    private val activity: Activity,
    private val ui: Ui,
    private val main: Handler,
    private val reqExport: Int,
    private val reqImport: Int,
    private val onSynced: () -> Unit,
    private val onToast: (String) -> Unit,
) {
    fun openMenu() {
        val actions = arrayOf(
            tr("Сканировать QR-код (Wi-Fi)"),
            tr("Ввести адрес и код вручную (Wi-Fi)"),
            tr("Экспорт в файл (.atlate.json)"),
            tr("Импорт из файла (.atlate.json)"),
        )
        AlertDialog.Builder(activity)
            .setTitle(tr("Синхронизация с ПК"))
            .setItems(actions) { _, which ->
                when (which) {
                    0 -> scanQr()
                    1 -> askManual()
                    2 -> {
                        val i = Intent(Intent.ACTION_CREATE_DOCUMENT)
                            .addCategory(Intent.CATEGORY_OPENABLE)
                            .setType("application/json")
                            .putExtra(Intent.EXTRA_TITLE, "atlate-sync.atlate.json")
                        activity.startActivityForResult(i, reqExport)
                    }
                    3 -> {
                        val i = Intent(Intent.ACTION_OPEN_DOCUMENT)
                            .addCategory(Intent.CATEGORY_OPENABLE)
                            .setType("*/*")
                        activity.startActivityForResult(i, reqImport)
                    }
                }
            }
            .setNegativeButton(tr("Отмена"), null)
            .show()
    }

    private fun scanQr() {
        val opts = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
            .enableAutoZoom()
            .build()
        GmsBarcodeScanning.getClient(activity, opts).startScan()
            .addOnSuccessListener { barcode ->
                val raw = barcode.rawValue.orEmpty()
                val ep = try {
                    Sync.parseSyncUri(raw)
                } catch (_: Exception) {
                    onToast(tr("Это не QR-код синхронизации ATlate"))
                    return@addOnSuccessListener
                }
                runWifiSync(ep.host, ep.port, token = ep.token, pin = "")
            }
            .addOnFailureListener {
                onToast(tr("Сканер QR недоступен — выберите «Ввести адрес и код вручную»"))
            }
    }

    private fun askManual() {
        val box = ui.vertical().apply { setPadding(ui.dp(20), ui.dp(12), ui.dp(20), ui.dp(4)) }
        var addr = ""
        var pin = ""
        box.addView(Field(activity, tr("Адрес ПК (IP:порт)"), "", "192.168.1.10:54321") { addr = it.trim() })
        box.addView(Field(activity, tr("Код синхронизации"), "", "123456") { pin = it.trim() }, lp().margins(activity, top = 10))
        AlertDialog.Builder(activity)
            .setTitle(tr("Синхронизация по Wi-Fi"))
            .setView(box)
            .setPositiveButton(tr("Синхронизировать")) { _, _ ->
                val parts = addr.removePrefix("http://").removePrefix("atlate-sync://").split(":")
                val host = parts.getOrNull(0)?.trim().orEmpty()
                val port = parts.getOrNull(1)?.trim()?.toIntOrNull() ?: 0
                if (host.isEmpty() || port <= 0 || pin.isEmpty()) {
                    onToast(tr("Укажите адрес в виде IP:порт и 6-значный код с экрана ПК"))
                    return@setPositiveButton
                }
                runWifiSync(host, port, token = "", pin = pin)
            }
            .setNegativeButton(tr("Отмена"), null)
            .show()
    }

    private fun runWifiSync(host: String, port: Int, token: String, pin: String) {
        val progress = Dialogs.progress(activity, tr("Синхронизирую с ПК…"))
        thread(isDaemon = true, name = "atlate-sync") {
            val result = try {
                Result.success(Sync.syncOverWifi(activity, host, port, token = token, pin = pin))
            } catch (e: Exception) {
                Result.failure(e)
            }
            main.post {
                if (activity.isFinishing || activity.isDestroyed) return@post
                if (progress.isShowing) progress.dismiss()
                result.onSuccess { stats ->
                    onSynced()
                    onToast(formatStats(stats))
                }.onFailure { e ->
                    onToast(e.message ?: tr("Не удалось подключиться к ПК. Проверьте, что оба устройства в одной сети Wi-Fi."))
                }
            }
        }
    }

    fun exportFile(uri: Uri) {
        thread(isDaemon = true, name = "atlate-sync-exp") {
            val ok = try {
                val bundle = Sync.exportBundle(activity)
                activity.contentResolver.openOutputStream(uri)?.use { it.write(bundle.toString(2).toByteArray(Charsets.UTF_8)) }
                bundle
            } catch (_: Exception) {
                null
            }
            main.post {
                if (activity.isFinishing || activity.isDestroyed) return@post
                if (ok != null) {
                    onToast(trf("Сохранено: %s глоссариев, %s слов, %s тайтлов",
                        ok.getJSONObject("glossaries").length(),
                        ok.getJSONArray("vocabulary").length(),
                        ok.getJSONArray("titles").length()))
                } else {
                    onToast(tr("Не удалось сохранить файл синхронизации"))
                }
            }
        }
    }

    fun importFile(uri: Uri) {
        thread(isDaemon = true, name = "atlate-sync-imp") {
            val result = try {
                val text = activity.contentResolver.openInputStream(uri)?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }
                    ?: throw IllegalStateException("empty")
                val (_, stats) = Sync.applyBundle(activity, JSONObject(text))
                Result.success(stats)
            } catch (e: Exception) {
                Result.failure(e)
            }
            main.post {
                if (activity.isFinishing || activity.isDestroyed) return@post
                result.onSuccess { stats ->
                    onSynced()
                    onToast(formatStats(stats))
                }.onFailure {
                    onToast(tr("Не удалось загрузить файл синхронизации"))
                }
            }
        }
    }

    private fun formatStats(stats: Sync.SyncStats): String =
        if (stats.totalAdded == 0) tr("Синхронизировано: новых записей не было, ваши данные переданы.")
        else trf("Синхронизировано: +%s глоссариев, +%s терминов, +%s слов, +%s тайтлов",
            stats.glossariesAdded, stats.glossaryEntriesAdded, stats.vocabAdded, stats.titlesAdded)
}
