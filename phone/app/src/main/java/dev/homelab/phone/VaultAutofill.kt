package dev.homelab.phone

import android.annotation.SuppressLint
import android.app.PendingIntent
import android.app.assist.AssistStructure
import android.content.Context
import android.content.Intent
import android.content.IntentSender
import android.content.pm.PackageManager
import android.graphics.drawable.Icon
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.service.autofill.AutofillService
import android.service.autofill.Dataset
import android.service.autofill.FillCallback
import android.service.autofill.FillRequest
import android.service.autofill.FillResponse
import android.service.autofill.InlinePresentation
import android.service.autofill.SaveCallback
import android.service.autofill.SaveInfo
import android.service.autofill.SaveRequest
import android.text.InputType
import android.view.View
import android.view.autofill.AutofillId
import android.view.autofill.AutofillManager
import android.view.autofill.AutofillValue
import android.widget.RemoteViews
import java.security.MessageDigest

/**
 * 2026-12-19 (owner: "suggest the password for the site or app I am typing the password into, like Samsung Pass"): Homelab
 * as the phone's autofill service. Android tells it which fields an app or web page shows; it offers the logins saved for
 * that site or app, a strong new password on a sign-up form, the 2FA code on a code page, and saves new logins.
 * Every fill needs the fingerprint (or the vault passphrase): the suggestion itself only holds the name and account.
 */
class HomelabAutofillService : AutofillService() {
    override fun onFillRequest(request: FillRequest, cancel: CancellationSignal, callback: FillCallback) {
        val r = runCatching {
            val form = FormReader.read(this, request.fillContexts.last().structure)
            if (form == null) null else AutofillAnswer.build(this, form, request)
        }
        callback.onSuccess(r.getOrNull())
    }

    override fun onSaveRequest(request: SaveRequest, callback: SaveCallback) {
        val forms = request.fillContexts.mapNotNull { runCatching { FormReader.read(this, it.structure) }.getOrNull() }
        val last = forms.lastOrNull { it.password.isNotEmpty() }
        if (last == null) { callback.onSuccess(); return }
        // the name may have been typed on the page before the password page
        val user = last.username.ifEmpty { forms.lastOrNull { it.username.isNotEmpty() && it.domain == last.domain && it.app == last.app }?.username.orEmpty() }
        PendingLogin.put(PendingLogin.Login(last.domain, last.app, last.appName, user, last.password))
        val i = Intent(this, VaultFillActivity::class.java).putExtra("do", "save")
        if (Build.VERSION.SDK_INT >= 28) callback.onSuccess(VaultFillActivity.sender(this, i)) else {
            callback.onSuccess(); runCatching { startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        }
    }
}

/** A login waiting for "save": kept in this app's memory only, never in an intent, and dropped after two minutes. */
internal object PendingLogin {
    class Login(val domain: String, val app: String, val appName: String, val username: String, val password: String)
    private var held: Pair<Long, Login>? = null
    @Synchronized fun put(l: Login) { held = System.currentTimeMillis() to l }
    @Synchronized fun take(): Login? = held?.takeIf { System.currentTimeMillis() - it.first < 120_000 }?.second.also { held = null }
}

/** The fields of one screen that matter for signing in. */
internal class LoginForm(
    val domain: String, val app: String, val appName: String,
    val user: List<AutofillId>, val pass: List<AutofillId>, val newPass: List<AutofillId>, val code: List<AutofillId>,
    val username: String, val password: String,
) { val ids get() = user + pass + newPass + code }

internal object FormReader {
    /** Only a browser may say "this is the page of site X"; any other app is matched by the app itself. */
    private val BROWSERS = setOf("com.android.chrome", "com.chrome.beta", "com.chrome.dev", "com.sec.android.app.sbrowser", "com.sec.android.app.sbrowser.beta",
        "org.mozilla.firefox", "org.mozilla.firefox_beta", "org.mozilla.fenix", "org.mozilla.focus", "com.microsoft.emmx", "com.brave.browser",
        "com.opera.browser", "com.opera.mini.native", "com.opera.gx", "com.vivaldi.browser", "com.duckduckgo.mobile.android", "org.torproject.torbrowser",
        "org.ironfoxoss.ironfox", "app.vanadium.browser", "com.kiwibrowser.browser")

    private class Seen(val id: AutofillId, val kind: FieldKind, val text: String, val typable: Boolean)

    fun read(ctx: Context, s: AssistStructure): LoginForm? {
        val pkg = s.activityComponent.packageName
        if (pkg == ctx.packageName) return null
        val seen = ArrayList<Seen>(); val domains = LinkedHashSet<String>()
        fun walk(n: AssistStructure.ViewNode) {
            if (n.visibility != View.VISIBLE) return
            n.webDomain?.takeIf { it.isNotBlank() }?.let { domains += cleanDomain(it) }
            val id = n.autofillId
            if (id != null && (n.autofillType == View.AUTOFILL_TYPE_TEXT || n.htmlInfo?.tag.equals("input", true))) {
                val attrs = n.htmlInfo?.attributes.orEmpty().associate { it.first.orEmpty().lowercase() to it.second.orEmpty() }
                val cls = n.inputType and InputType.TYPE_MASK_CLASS; val v = n.inputType and InputType.TYPE_MASK_VARIATION
                val text = cls == InputType.TYPE_CLASS_TEXT
                val secret = text && (v == InputType.TYPE_TEXT_VARIATION_PASSWORD || v == InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD || v == InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD)
                val mail = text && (v == InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS || v == InputType.TYPE_TEXT_VARIATION_WEB_EMAIL_ADDRESS)
                val words = listOf(n.idEntry, n.hint, attrs["name"], attrs["id"], attrs["placeholder"], attrs["aria-label"], attrs["label"]).filterNotNull().joinToString(" ")
                val kind = fieldKind(n.autofillHints.orEmpty().toList() + listOfNotNull(attrs["autocomplete"]), attrs["type"].orEmpty().lowercase(), secret, mail, words)
                val value = n.autofillValue?.takeIf { it.isText }?.textValue?.toString() ?: n.text?.toString().orEmpty()
                seen += Seen(id, kind, value, text || attrs["type"].orEmpty().lowercase() in setOf("", "text", "tel", "email"))
            }
            for (i in 0 until n.childCount) walk(n.getChildAt(i))
        }
        for (w in 0 until s.windowNodeCount) walk(s.getWindowNodeAt(w).rootViewNode)
        fun of(k: FieldKind) = seen.filter { it.kind == k }
        var pass = of(FieldKind.PASSWORD); var fresh = of(FieldKind.NEW_PASSWORD)
        if (fresh.isEmpty() && pass.size >= 2) { fresh = pass; pass = emptyList() }                 // password + repeat = signing up
        else if (fresh.isNotEmpty() && pass.size == 1 && of(FieldKind.USER).isNotEmpty() && seen.indexOf(pass[0]) < seen.indexOf(fresh[0]) && fresh.size == 1) {
            fresh = pass + fresh; pass = emptyList()                                                 // "password" then "confirm password"
        }
        var user = of(FieldKind.USER)
        if (user.isEmpty() && (pass + fresh).isNotEmpty()) {                                        // an unnamed text box right before the password
            val at = seen.indexOf((pass + fresh).first())
            user = listOfNotNull(seen.take(at).lastOrNull { it.kind == FieldKind.OTHER && it.typable && it.text.length < 100 })
        }
        val code = of(FieldKind.CODE)
        if ((user + pass + fresh + code).isEmpty()) return null
        val browser = pkg in BROWSERS
        if (browser && domains.size != 1) return null           // no site, or a page inside another site's page: offer nothing
        val name = runCatching { ctx.packageManager.run { getApplicationLabel(getApplicationInfo(pkg, 0)).toString() } }.getOrDefault(pkg)
        return LoginForm(if (browser) domains.first() else "", if (browser) "" else appKey(pkg, cert(ctx, pkg)), if (browser) domains.first() else name,
            user.map { it.id }, pass.map { it.id }, fresh.map { it.id }, code.map { it.id },
            user.firstOrNull { it.text.isNotBlank() }?.text.orEmpty().trim(), (fresh + pass).firstOrNull { it.text.isNotEmpty() }?.text.orEmpty())
    }

    @SuppressLint("PackageManagerGetSignatures")
    @Suppress("DEPRECATION")
    private fun cert(ctx: Context, pkg: String): String = runCatching {
        val pm = ctx.packageManager
        val sig = if (Build.VERSION.SDK_INT >= 28) pm.getPackageInfo(pkg, PackageManager.GET_SIGNING_CERTIFICATES).signingInfo.let {
            if (it.hasMultipleSigners()) it.apkContentsSigners else it.signingCertificateHistory.take(1).toTypedArray() }   // the first key: survives a key change
            else pm.getPackageInfo(pkg, PackageManager.GET_SIGNATURES).signatures
        MessageDigest.getInstance("SHA-256").digest(sig!!.map { it.toByteArray() }.sortedBy { it.contentHashCode() }.first()).joinToString("") { "%02x".format(it) }
    }.getOrDefault("")
}

internal object AutofillAnswer {
    private const val MAX_ROWS = 4

    fun build(ctx: Context, form: LoginForm, request: FillRequest): FillResponse? {
        if (AutofillIndex.server(ctx) == null) return null       // no vault opened on this phone yet
        val all = AutofillIndex.rows(ctx)
        val hits = AutofillIndex.matches(all, form.domain, form.app)
        val chips = Chips(ctx, request)
        val out = FillResponse.Builder()
        var n = 0
        val login = form.user + form.pass
        if (form.code.isNotEmpty()) hits.filter { it.code }.take(MAX_ROWS).forEach {
            out.addDataset(row(ctx, chips, form.code, "2FA code: ${it.title}", it.username, fill(ctx, it.id, "code", form.code, emptyList()))); n++
        }
        if (login.isNotEmpty() && form.newPass.isEmpty()) hits.filter { it.password }.take(MAX_ROWS).forEach {
            out.addDataset(row(ctx, chips, login, it.username.ifBlank { it.title }, it.title, fill(ctx, it.id, "login", form.user, form.pass))); n++
        }
        if (form.newPass.isNotEmpty()) {
            val pw = generatePassword()
            val b = Dataset.Builder()
            val v = view(ctx, "Use a strong password", pw); val c = chips.next("Strong password", pw)
            form.newPass.forEach { b.add(it, AutofillValue.forText(pw), v, c) }
            out.addDataset(b.build()); n++
        }
        val rest = if (form.code.isNotEmpty() && login.isEmpty()) form.code else login + form.newPass.filter { form.pass.isEmpty() && form.user.isEmpty() }
        if (rest.isNotEmpty() && all.isNotEmpty()) {
            val what = if (rest === form.code) "code" else "login"
            val i = Intent(ctx, VaultFillActivity::class.java).putExtra("do", "pick").putExtra("what", what).putExtra("domain", form.domain).putExtra("app", form.app)
                .putExtra("name", form.appName).ids(if (what == "code") form.code else form.user, if (what == "code") emptyList() else form.pass)
            out.addDataset(row(ctx, chips, rest, "Search the vault…", "Homelab", VaultFillActivity.sender(ctx, i))); n++
        }
        val secret = form.newPass + form.pass
        if (secret.isNotEmpty() || form.user.isNotEmpty()) {
            val type = (if (secret.isNotEmpty()) SaveInfo.SAVE_DATA_TYPE_PASSWORD else 0) or SaveInfo.SAVE_DATA_TYPE_USERNAME
            val save = SaveInfo.Builder(type, (secret.ifEmpty { form.user }).take(1).toTypedArray())
            val more = (secret.drop(1) + if (secret.isEmpty()) form.user.drop(1) else form.user)
            if (more.isNotEmpty()) save.setOptionalIds(more.toTypedArray())
            var flags = SaveInfo.FLAG_SAVE_ON_ALL_VIEWS_INVISIBLE
            if (secret.isEmpty() && Build.VERSION.SDK_INT >= 29) flags = flags or SaveInfo.FLAG_DELAY_SAVE     // name first, password on the next page
            if (secret.isNotEmpty() || Build.VERSION.SDK_INT >= 29) { out.setSaveInfo(save.setFlags(flags).build()); n++ }
        }
        return if (n == 0) null else out.build()
    }

    private fun Intent.ids(user: List<AutofillId>, pass: List<AutofillId>) =
        putParcelableArrayListExtra("user", ArrayList(user)).putParcelableArrayListExtra("pass", ArrayList(pass))

    private fun fill(ctx: Context, entry: String, what: String, user: List<AutofillId>, pass: List<AutofillId>): IntentSender =
        VaultFillActivity.sender(ctx, Intent(ctx, VaultFillActivity::class.java).putExtra("do", "fill").putExtra("entry", entry).putExtra("what", what).ids(user, pass))

    private fun row(ctx: Context, chips: Chips, ids: List<AutofillId>, title: String, sub: String, auth: IntentSender): Dataset {
        val b = Dataset.Builder(); val v = view(ctx, title, sub); val c = chips.next(title, sub)
        ids.forEach { b.add(it, null, v, c) }
        return b.setAuthentication(auth).build()
    }

    @Suppress("DEPRECATION")
    private fun Dataset.Builder.add(id: AutofillId, value: AutofillValue?, v: RemoteViews, chip: InlinePresentation?) {
        if (Build.VERSION.SDK_INT >= 30 && chip != null) setValue(id, value, v, chip) else setValue(id, value, v)
    }

    fun view(ctx: Context, title: String, sub: String) = RemoteViews(ctx.packageName, R.layout.autofill_row).apply {
        setTextViewText(R.id.autofill_title, title); setTextViewText(R.id.autofill_sub, sub)
        setViewVisibility(R.id.autofill_sub, if (sub.isBlank()) View.GONE else View.VISIBLE)
    }

    /** The values handed back after the fingerprint. */
    @Suppress("DEPRECATION")
    fun dataset(ctx: Context, e: VaultEntry, what: String, user: List<AutofillId>, pass: List<AutofillId>): Dataset? {
        val v = view(ctx, e.title, e.username); val b = Dataset.Builder(v); var n = 0
        fun put(ids: List<AutofillId>, text: String) { if (text.isNotEmpty()) ids.forEach { b.setValue(it, AutofillValue.forText(text), v); n++ } }
        if (what == "code") { if (e.totpSecret.isNotEmpty()) putCode(user, e.code(), ::put) } else { put(user, e.username); put(pass, e.password) }
        return if (n == 0) null else b.build()
    }

    /** Some pages have one box per digit. */
    private fun putCode(ids: List<AutofillId>, code: String, put: (List<AutofillId>, String) -> Unit) =
        if (ids.size == code.length) ids.forEachIndexed { i, id -> put(listOf(id), code[i].toString()) } else put(ids.take(1), code)

    /** The suggestions in the keyboard's own bar (Android 11+), when the keyboard asks for them. */
    private class Chips(val ctx: Context, request: FillRequest) {
        private val specs = if (Build.VERSION.SDK_INT >= 30) request.inlineSuggestionsRequest?.inlinePresentationSpecs.orEmpty() else emptyList()
        private var used = 0
        private val max = if (Build.VERSION.SDK_INT >= 30) request.inlineSuggestionsRequest?.maxSuggestionCount ?: 0 else 0
        @SuppressLint("RestrictedApi")
        fun next(title: String, sub: String): InlinePresentation? {
            if (Build.VERSION.SDK_INT < 30 || used >= max || specs.isEmpty()) return null
            val spec = specs[minOf(used, specs.size - 1)]
            return runCatching {
                if (androidx.autofill.inline.UiVersions.INLINE_UI_VERSION_1 !in androidx.autofill.inline.UiVersions.getVersions(spec.style)) return null
                val about = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
                val c = androidx.autofill.inline.v1.InlineSuggestionUi.newContentBuilder(about).setTitle(title).setContentDescription("$title $sub, Homelab")
                    .setStartIcon(Icon.createWithResource(ctx, R.drawable.ic_stat_homelab))
                if (sub.isNotBlank()) c.setSubtitle(sub)
                used++
                InlinePresentation(c.build().slice, spec, false)
            }.getOrNull()
        }
    }
}

/** Is Homelab the phone's autofill service, and the page where it is chosen. */
internal object AutofillSetup {
    fun supported(ctx: Context) = runCatching { ctx.getSystemService(AutofillManager::class.java)?.isAutofillSupported == true }.getOrDefault(false)
    fun on(ctx: Context) = runCatching { ctx.getSystemService(AutofillManager::class.java)?.hasEnabledAutofillServices() == true }.getOrDefault(false)
    fun choose(ctx: Context): Boolean {
        val pick = Intent(android.provider.Settings.ACTION_REQUEST_SET_AUTOFILL_SERVICE, android.net.Uri.parse("package:${ctx.packageName}"))
        return listOf(pick, Intent(android.provider.Settings.ACTION_SETTINGS)).any { i -> runCatching { ctx.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess }
    }
}
