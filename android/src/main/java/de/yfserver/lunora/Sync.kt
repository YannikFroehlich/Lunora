package de.yfserver.lunora

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.webkit.CookieManager
import android.webkit.WebSettings
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

/** One row of a widget. */
data class Item(val id: Long, val title: String, val detail: String, val emoji: String, val done: Boolean, val overdue: Boolean)

/** What the widgets show: the server's last answer with the ticks still waiting to be sent on top. */
object Store {
    private fun prefs(context: Context) = context.getSharedPreferences("widgets", Context.MODE_PRIVATE)

    fun signedOut(context: Context) = prefs(context).getBoolean("signedOut", false)

    /** kind: "shopping", "tasks" or "events", the keys of the server's answer. Null: nothing loaded yet, or the area is off. */
    @Synchronized
    fun items(context: Context, kind: String): List<Item>? {
        val rows = JSONObject(prefs(context).getString("data", "{}")!!).optJSONArray(kind) ?: return null
        val waiting = queue(context).filter { it.getString("kind") == actionKind(kind) }
            .associate { it.getLong("id") to it.getBoolean("done") }
        return (0 until rows.length()).map { rows.getJSONObject(it) }.map {
            Item(
                it.getLong("id"), it.getString("title"), it.optString("detail"), it.optString("emoji"),
                waiting[it.getLong("id")] ?: it.getBoolean("done"), it.optBoolean("overdue"),
            )
        }.filter { kind == "shopping" || !it.done }.sortedBy { it.done }
    }

    fun actionKind(kind: String) = if (kind == "tasks") "task" else kind

    @Synchronized
    fun queue(context: Context): List<JSONObject> {
        val stored = JSONArray(prefs(context).getString("queue", "[]"))
        return (0 until stored.length()).map { stored.getJSONObject(it) }
    }

    /** Remembers a tick. It names the wanted state, so only the last one per row counts. */
    @Synchronized
    fun tick(context: Context, action: String, id: Long, done: Boolean) {
        val rest = queue(context).filterNot { it.getString("kind") == action && it.getLong("id") == id }
        saveQueue(context, rest + JSONObject().put("kind", action).put("id", id).put("done", done))
    }

    /** The server has `sent`; a row ticked again in the meantime differs from it and stays. */
    @Synchronized
    fun received(context: Context, data: String?, sent: List<JSONObject>, signedOut: Boolean = false) {
        val sentKeys = sent.map { it.toString() }.toSet()
        saveQueue(context, queue(context).filterNot { it.toString() in sentKeys })
        // commit: the job may end the process right after
        prefs(context).edit().putString("data", data ?: "{}").putBoolean("signedOut", signedOut).commit()
    }

    private fun saveQueue(context: Context, queue: List<JSONObject>) {
        prefs(context).edit().putString("queue", JSONArray(queue).toString()).commit()
    }
}

/** Plain requests with the WebView's own session cookies, so there is one sign-in for page and widgets. */
object Http {
    class Response(val status: Int, val body: String)

    fun request(context: Context, path: String, body: String? = null, type: String = "application/json"): Response {
        val cookies = CookieManager.getInstance()
        val url = BuildConfig.BASE_URL + path
        val connection = URL(url).openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 15_000
            connection.readTimeout = 30_000
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("User-Agent", WebSettings.getDefaultUserAgent(context))
            val sent = cookies.getCookie(url)
            sent?.let { connection.setRequestProperty("Cookie", it) }
            if (body != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", type)
                // Django's CSRF check: the cookie's token once more as a header, and our own origin
                connection.setRequestProperty("Referer", "${BuildConfig.BASE_URL}/")
                sent?.split("; ")?.firstOrNull { it.startsWith("csrftoken=") }
                    ?.let { connection.setRequestProperty("X-CSRFToken", it.substringAfter("=")) }
                connection.outputStream.use { it.write(body.toByteArray()) }
            }
            val status = connection.responseCode
            connection.headerFields.filterKeys { it.equals("Set-Cookie", ignoreCase = true) }
                .values.flatten().forEach { cookies.setCookie(url, it) }
            cookies.flush()
            val stream = if (status < 400) connection.inputStream else connection.errorStream
            return Response(status, stream?.bufferedReader()?.use { it.readText() }.orEmpty())
        } finally {
            connection.disconnect()
        }
    }
}

object Sync {
    /** Sends waiting ticks and loads all lists as soon as there is a connection. */
    fun schedule(context: Context) {
        val job = JobInfo.Builder(1, ComponentName(context, SyncJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setExpedited(true)
            .build()
        val scheduler = context.getSystemService(JobScheduler::class.java)
        // Android limits how much expedited work an app gets; beyond that it runs as a normal job.
        if (scheduler.schedule(job) != JobScheduler.RESULT_SUCCESS) {
            scheduler.schedule(
                JobInfo.Builder(1, ComponentName(context, SyncJob::class.java))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build()
            )
        }
    }

    /** True when done, false to try again later. One at a time, so an older answer can't win. */
    @Synchronized
    fun run(context: Context): Boolean {
        val queue = Store.queue(context).take(500) // MAX_WIDGET_ACTIONS on the server
        val response = try {
            val body = if (queue.isEmpty()) null else JSONObject().put("actions", JSONArray(queue)).toString()
            Http.request(context, "/app/widgets/", body)
        } catch (e: IOException) {
            return false
        }
        when (response.status) {
            200 -> {
                // A captive portal answers 200 too, but not with our JSON
                val valid = runCatching { JSONObject(response.body).has("shopping") }.getOrDefault(false)
                if (!valid) return false
                Store.received(context, response.body, queue)
            }
            // Signed out: nothing personal stays on the home screen, waiting ticks go out after the next sign-in
            401 -> Store.received(context, null, emptyList(), signedOut = true)
            // The server can't read these and never will
            400 -> { Store.received(context, null, queue); return false }
            else -> return false
        }
        return true
    }
}

class SyncJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        thread {
            val done = Sync.run(this)
            Widgets.update(this)
            jobFinished(params, !done)
        }
        return true
    }

    override fun onStopJob(params: JobParameters) = true
}
