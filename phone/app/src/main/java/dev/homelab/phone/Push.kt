package dev.homelab.phone

import android.content.Context
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.UnifiedPush
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage

/**
 * Instant alerts without Google (F1), through UnifiedPush: a distributor app on the phone (e.g. ntfy)
 * keeps the only open connection, to a push server — by default the Homelab agent itself
 * (`https://<your server>/push`). A push carries nothing private: it only wakes the app, which then
 * fetches the news through the encrypted channel, exactly as the 15-minute check does.
 *
 * One registration ("instance") per paired server, named by the server's id.
 */
object Push {
    internal val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO)

    /** What the settings screen shows: "", or a sentence about the state. */
    val status = MutableStateFlow("")

    fun distributors(ctx: Context): List<String> = runCatching { UnifiedPush.getDistributors(ctx) }.getOrDefault(emptyList())

    /** Turn push on: use the phone's distributor (asks once if there are several) and register every server. */
    fun enable(ctx: Context) {
        if (distributors(ctx).isEmpty()) {
            status.value = "Install a UnifiedPush app first (for example ntfy from F-Droid), then try again."
            return
        }
        UnifiedPush.tryUseCurrentOrDefaultDistributor(ctx) { ok ->
            if (!ok) { status.value = "No push app was chosen."; return@tryUseCurrentOrDefaultDistributor }
            status.value = "Asking ${UnifiedPush.getAckDistributor(ctx) ?: "the push app"} for an address…"
            Repo.servers.value.forEach { s -> UnifiedPush.register(ctx, s.id, null, null) }
        }
    }

    fun disable(ctx: Context) {
        Repo.servers.value.forEach { s ->
            runCatching { UnifiedPush.unregister(ctx, s.id) }
            Push.scope.launch { runCatching { Repo.pushUnregister(s.id) } }
        }
        status.value = ""
    }

    /** A push arrived: check that server now (quietly, like the 15-minute check, but at once). */
    fun wake(ctx: Context) {
        // a plain one-time request: expedited work would need its own notification on Android 11 and older
        val work = OneTimeWorkRequestBuilder<AlertWorker>().build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("push-sync", ExistingWorkPolicy.REPLACE, work)
    }
}

/** The connector's callbacks: new addresses go to the agent, messages wake the alert check. */
class HomelabPushService : PushService() {
    override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
        Push.scope.launch {
            runCatching { Repo.pushRegister(instance, endpoint.url) }
                .onSuccess { Push.status.value = "Push alerts on — they arrive within seconds." }
                .onFailure { Push.status.value = "The server refused the push address: ${it.message}" }
        }
    }

    override fun onMessage(message: PushMessage, instance: String) {
        Push.wake(applicationContext)
    }

    override fun onRegistrationFailed(reason: FailedReason, instance: String) {
        Push.status.value = "The push app couldn't register ($reason)."
    }

    override fun onUnregistered(instance: String) {
        Push.scope.launch { runCatching { Repo.pushUnregister(instance) } }
    }
}
