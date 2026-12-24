package dev.homelab.phone

import android.content.Context
import androidx.compose.runtime.Composable
import com.jcraft.jsch.ChannelExec
import com.jcraft.jsch.JSch
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream

/**
 * Offline fallback: restart the Homelab agent with a direct SSH connection to the server's Wi-Fi
 * address. The in-app terminal normally relays SSH through the agent, which is useless when that
 * agent is the thing that is down; this one opens a real socket to port 22 with the same phone key.
 *
 * The command is fixed and allowlisted on the phone. It never comes from a prompt, a server reply or
 * the UI. It needs the sudoers rule the normal installer adds for `systemctl restart *.service`.
 */
object AgentWake {
    private const val RESTART_COMMAND =
        "set -e; " +
            "sudo -n systemctl restart homelab-agent.service; " +
            "for i in \$(seq 1 90); do " +
            "if systemctl is-active --quiet homelab-agent.service && curl -fsS -m 2 -o /dev/null http://127.0.0.1:8791/lan/hello; then " +
            "echo 'homelab-agent restarted and answering'; exit 0; fi; " +
            "sleep 2; done; echo 'homelab-agent restarted but is not answering yet'; exit 1"

    /** Restart just the agent; the PC stays up. Returns a short message for the app's toast. */
    suspend fun restart(ctx: Context, s: Server): String = withContext(Dispatchers.IO) {
        val host = runCatching { java.net.URI(s.lanUrl).host }.getOrNull()
            ?: throw IllegalStateException("No Wi-Fi address saved for ${s.name}")
        if (!Net.onWifi(ctx)) throw IllegalStateException("Connect to home Wi-Fi to restart the agent over SSH")

        val user = SshKey.user(ctx, s.id) ?: throw IllegalStateException("Connect once in the Terminal first, so the app knows the user name")
        val (prv, pub) = SshKey.pair(ctx)
        val jsch = JSch()
        jsch.addIdentity("homelab-phone", prv, pub.toByteArray(), null)
        jsch.setHostKeyRepository(PinnedHostKeys(ctx, s.id))

        val out = ByteArrayOutputStream()
        val err = ByteArrayOutputStream()
        val session = jsch.getSession(user, host, 22)
        lateinit var output: java.io.InputStream
        val channel = try {
            session.setConfig("StrictHostKeyChecking", "yes")   // pinned by PinnedHostKeys; never auto-accept a new host key
            session.setConfig("PreferredAuthentications", "publickey")
            session.setServerAliveInterval(15_000)
            session.connect(15_000)
            (session.openChannel("exec") as ChannelExec).apply {
                setCommand(RESTART_COMMAND)
                setErrStream(err)
                output = inputStream          // both before connect, or the first output can be lost
                connect(15_000)
            }
        } catch (e: Exception) {
            runCatching { session.disconnect() }
            throw IllegalStateException("SSH to $host failed: ${e.message ?: e.javaClass.simpleName}")
        }

        val pump = Thread({
            try {
                output.use { it.copyTo(out) }
            } catch (_: Exception) {
                // The channel can close while we are reading; the exit status below is authoritative.
            }
        }, "agent-wake-reader").apply { isDaemon = true }
        pump.start()
        pump.join(180_000)
        // the end of the output can arrive a moment before the exit status
        val until = System.currentTimeMillis() + 5_000
        while (!pump.isAlive && !channel.isClosed && System.currentTimeMillis() < until) Thread.sleep(50)
        val exit = channel.exitStatus
        runCatching { channel.disconnect() }
        runCatching { session.disconnect() }

        if (pump.isAlive) throw IllegalStateException("SSH restart timed out after 180 seconds")
        val detail = (err.toString() + out.toString()).trim().take(400)
        if (exit == 0) "Agent restarted over Wi-Fi SSH." else
            throw IllegalStateException("SSH restart failed: " + detail.ifBlank { "exit $exit" })
    }
}

/** "Restart agent" control shown when the API is unreachable: it works without the agent. */
@Composable
fun AgentWakeButton(s: Server, r: Runner, onResult: (String) -> Unit) {
    HlButton(if (r.busy) "Restarting agent…" else "Restart agent (SSH)", enabled = !r.busy, small = true) {
        r.run { onResult(Repo.restartAgentSsh(s.id)) }
    }
}
