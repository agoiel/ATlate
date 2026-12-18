package com.manhwatranslator

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.view.View
import android.widget.FrameLayout
import android.widget.TextView
import com.manhwatranslator.core.Glossary
import com.manhwatranslator.core.GlossaryStore
import com.manhwatranslator.core.I18n
import com.manhwatranslator.core.Languages
import com.manhwatranslator.core.Settings
import com.manhwatranslator.core.TitleProfile
import com.manhwatranslator.core.TitleStore
import com.manhwatranslator.core.Translators
import com.manhwatranslator.core.tr
import com.manhwatranslator.core.trf

/** Карточка «Тайтл и глоссарий» и управление авто-глоссарием на главном экране Android. */
class MainTitles(
    private val activity: Activity,
    private val s: Settings,
    private val ui: Ui,
    private val onContextChanged: () -> Unit,
    private val onResetSession: () -> Unit,
    private val onOpenSync: () -> Unit,
    private val onToast: (String) -> Unit,
) {
    private lateinit var titlePicker: PickerView
    private lateinit var glossPicker: PickerView
    private lateinit var autoGloss: SwitchRow
    private lateinit var autoGlossHint: TextView

    fun buildCard(): View {
        val card = ui.card()
        card.addView(ui.cardHeader(tr("Тайтл"), R.drawable.ic_book, tr("Контекст, глоссарий, область и языки — свои у каждой манхвы")))
        titlePicker = PickerView(activity, tr("АКТИВНЫЙ ТАЙТЛ")) { pickTitle() }
        card.addView(titlePicker, lp().margins(activity, top = 14))
        val trow = ui.horizontal()
        val manage = PillButton(activity, tr("Управление"), null, PillStyle.OUTLINE, 44)
        manage.onClick { titleActions() }
        val newTitle = PillButton(activity, tr("Новый"), R.drawable.ic_plus, PillStyle.TONAL, 44)
        newTitle.onClick { createTitle() }
        trow.addView(manage, lp(0, weight = 1f))
        trow.addView(newTitle, lp(0, weight = 1f).margins(activity, start = 10))
        card.addView(trow, lp().margins(activity, top = 10))

        glossPicker = PickerView(activity, tr("ГЛОССАРИЙ")) { pickGlossary() }
        card.addView(glossPicker, lp().margins(activity, top = 16))
        val row = ui.horizontal()
        val edit = PillButton(activity, tr("Изменить"), null, PillStyle.OUTLINE, 44)
        edit.onClick { openGlossary(s.glossary.ifBlank { null }) }
        val create = PillButton(activity, tr("Новый"), R.drawable.ic_plus, PillStyle.TONAL, 44)
        create.onClick { openGlossary(null) }
        row.addView(edit, lp(0, weight = 1f))
        row.addView(create, lp(0, weight = 1f).margins(activity, start = 10))
        card.addView(row, lp().margins(activity, top = 10))
        val autoNew = PillButton(activity, tr("Авто-глоссарий"), R.drawable.ic_bolt, PillStyle.TONAL, 44)
        autoNew.onClick { createAutoGlossary() }
        card.addView(autoNew, lp().margins(activity, top = 10))
        autoGloss = SwitchRow(activity, tr("Пополнять глоссарий сам"),
            tr("ИИ-переводчик добавляет новые имена и термины, повторы пропускаются"), false) { setGlossaryAuto(it) }
        card.addView(autoGloss, lp().margins(activity, top = 6))
        autoGlossHint = ui.caption("")
        card.addView(autoGlossHint, lp().margins(activity, top = 2))
        val syncBtn = PillButton(activity, tr("Синхронизация с ПК"), R.drawable.ic_refresh, PillStyle.TONAL, 44)
        syncBtn.onClick { onOpenSync() }
        card.addView(syncBtn, lp().margins(activity, top = 12))
        return card
    }

    private fun currentGlossary() = s.glossary.takeIf { it.isNotBlank() }?.let { GlossaryStore.load(activity, it) }

    /** Переключатель «Пополнять сам» — по текущему глоссарию; подсказка — почему он недоступен. */
    fun refreshAutoGlossary() {
        if (!::autoGloss.isInitialized) return
        val g = currentGlossary()
        val universal = s.glossary.startsWith("universal_")
        autoGloss.checked = g != null && g.auto && !universal
        autoGloss.isEnabled = g != null && !universal
        autoGloss.alpha = if (autoGloss.isEnabled) 1f else 0.5f
        val llm = Translators.create(s).usesLlm
        val hint = when {
            g != null && !g.fits(s.targetLang) -> trf("Этот глоссарий — для перевода на %s, поэтому сейчас он не используется. Выберите другой или создайте авто-глоссарий.",
                I18n.lower(Languages.nameOf(g.targetLang)))
            g == null -> tr("Выберите или создайте глоссарий — или нажмите «Авто-глоссарий».")
            universal -> tr("Встроенный универсальный глоссарий не пополняется — нажмите «Авто-глоссарий».")
            g.auto && !llm -> tr("Пополнение работает только с ИИ-переводчиками (Gemini, Claude, OpenAI-совместимые). С выбранным переводчиком глоссарий только используется.")
            g.auto -> trf("Добавлено автоматически: %s. Такие записи помечены [авто] в редакторе — проверьте их.", g.autoCount)
            else -> ""
        }
        autoGlossHint.text = hint
        autoGlossHint.visibility = if (hint.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun setGlossaryAuto(on: Boolean) {
        val g = currentGlossary()
        if (g == null || s.glossary.startsWith("universal_")) return refreshAutoGlossary()
        g.auto = on
        GlossaryStore.save(activity, s.glossary, g)
        refreshAutoGlossary()
    }

    private fun createAutoGlossary() {
        val title = TitleStore.load(activity, s.activeTitle)
        askName(tr("Новый авто-глоссарий"), title?.name ?: "") { name ->
            val file = GlossaryStore.fileNameFor(activity, name)
            GlossaryStore.save(activity, file, Glossary(name, s.sourceLang, emptyList(), auto = true, targetLang = s.targetLang))
            s.glossary = file
            title?.let { it.glossary = file; TitleStore.save(activity, it) }
            refresh()
            onToast(if (Translators.create(s).usesLlm) tr("Авто-глоссарий создан: новые имена и термины будут добавляться при переводе.")
                    else tr("Авто-глоссарий создан. Чтобы он пополнялся, выберите ИИ-переводчик (Gemini, Claude или OpenAI-совместимый)."))
        }
    }

    fun refresh() {
        if (!::titlePicker.isInitialized) return
        TitleStore.load(activity, s.activeTitle)?.let { t ->
            if (t.glossary != s.glossary) s.glossary = t.glossary
            titlePicker.setValue(trf("%s · %s реплик в памяти", t.name, t.history.size))
        } ?: run {
            if (s.activeTitle.isNotBlank()) s.activeTitle = ""
            titlePicker.setValue(tr("Без тайтла — контекст только до выхода"))
        }
        val g = s.glossary.takeIf { it.isNotBlank() }?.let { GlossaryStore.load(activity, it) }
        if (g == null && s.glossary.isNotBlank()) s.glossary = ""
        glossPicker.setValue(g?.let {
            trf("%s · %s зап.", GlossaryStore.title(s.glossary, it), it.entries.size) + if (it.auto) tr(" · авто") else ""
        } ?: tr("Без глоссария"))
        refreshAutoGlossary()
    }

    private fun pickGlossary() {
        val files = GlossaryStore.list(activity)
        val names = listOf(tr("Без глоссария")) + files.map { f -> GlossaryStore.load(activity, f)?.let { GlossaryStore.title(f, it) } ?: f }
        val cur = files.indexOf(s.glossary) + 1
        AlertDialog.Builder(activity).setTitle(tr("Глоссарий"))
            .setSingleChoiceItems(names.toTypedArray(), cur) { d, which ->
                s.glossary = if (which == 0) "" else files[which - 1]
                TitleStore.load(activity, s.activeTitle)?.let { t -> t.glossary = s.glossary; TitleStore.save(activity, t) }
                refresh()
                d.dismiss()
            }.show()
    }

    private fun pickTitle() {
        val titles = TitleStore.list(activity)
        val names = listOf(tr("Без тайтла")) + titles.map { trf("%s · %s реплик", it.name, it.lines) }
        val cur = titles.indexOfFirst { it.id == s.activeTitle } + 1
        AlertDialog.Builder(activity).setTitle(tr("Тайтл"))
            .setSingleChoiceItems(names.toTypedArray(), cur) { d, which ->
                d.dismiss()
                selectTitle(if (which == 0) "" else titles[which - 1].id)
            }
            .setPositiveButton(tr("Новый")) { _, _ -> createTitle() }
            .show()
    }

    private fun selectTitle(id: String) {
        val old = s.activeTitle
        if (old.isNotBlank() && old != id) TitleProfile.remember(activity, old, s)
        s.activeTitle = id
        val t = TitleStore.load(activity, id)
        t?.let { s.glossary = it.glossary }
        val changed = t?.profile?.let { TitleProfile.apply(it, s) } ?: false
        onContextChanged()
        if (changed) {
            activity.recreate()
        } else {
            refresh()
        }
    }

    private fun askName(title: String, initial: String, onOk: (String) -> Unit) {
        val f = Field(activity, "", initial, tr("Например: мой любимый тайтл"))
        val box = FrameLayout(activity).apply { setPadding(ui.dp(20), ui.dp(8), ui.dp(20), 0); addView(f) }
        AlertDialog.Builder(activity).setTitle(title).setView(box)
            .setPositiveButton(tr("Сохранить")) { _, _ ->
                val name = f.edit.text.toString().trim()
                if (name.isEmpty()) onToast(tr("Введите название тайтла")) else onOk(name)
            }
            .setNegativeButton(tr("Отмена"), null)
            .show()
    }

    private fun createTitle() {
        askName(tr("Новый тайтл"), "") { name ->
            val glossary = GlossaryStore.universalFor(activity, s.sourceLang) ?: ""
            val t = TitleStore.create(activity, name, glossary)
            selectTitle(t.id)
            onToast(trf("Тайтл «%s» создан. Контекст будет сохраняться в памяти телефона", name))
        }
    }

    private fun titleActions() {
        val t = TitleStore.load(activity, s.activeTitle)
        if (t == null) {
            AlertDialog.Builder(activity).setTitle(tr("Тайтл"))
                .setMessage(tr("Сейчас тайтл не выбран: контекст хранится только до выхода из переводчика. Создайте тайтл, чтобы контекст и глоссарий сохранялись для каждой манхвы."))
                .setPositiveButton(tr("Новый")) { _, _ -> createTitle() }
                .setNeutralButton(tr("Очистить контекст")) { _, _ -> onResetSession() }
                .setNegativeButton(tr("Отмена"), null)
                .show()
            return
        }
        val actions = arrayOf(tr("Переименовать"), tr("Очистить контекст"), tr("Удалить тайтл"))
        AlertDialog.Builder(activity).setTitle(t.name)
            .setItems(actions) { _, which ->
                when (which) {
                    0 -> askName(tr("Переименовать"), t.name) { name ->
                        t.name = name
                        TitleStore.save(activity, t)
                        refresh()
                    }
                    1 -> {
                        TitleStore.clearContext(activity, t.id)
                        onContextChanged()
                        refresh()
                        onToast(tr("Контекст тайтла очищен"))
                    }
                    2 -> AlertDialog.Builder(activity).setTitle(tr("Удалить тайтл?"))
                        .setMessage(tr("Сохранённые реплики и кэш переводов этого тайтла будут удалены. Глоссарий останется."))
                        .setPositiveButton(tr("Удалить")) { _, _ ->
                            TitleStore.delete(activity, t.id)
                            selectTitle("")
                        }
                        .setNegativeButton(tr("Отмена"), null)
                        .show()
                }
            }.show()
    }

    private fun openGlossary(file: String?) {
        val i = Intent(activity, GlossaryActivity::class.java)
        if (file != null) i.putExtra(GlossaryActivity.EXTRA_FILE, file)
        activity.startActivity(i)
    }
}
