package de.yfserver.lunora

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Paint
import android.net.Uri
import android.view.View
import android.widget.RemoteViews

/** kind: "shopping", "tasks" or "events", see Store.items. */
abstract class ListWidget(val kind: String, val title: String, val path: String, val addPath: String, val emptyText: String) :
    AppWidgetProvider() {
    // Placed, resized, after a restart and every 30 minutes (updatePeriodMillis)
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        Widgets.update(context)
        Sync.schedule(context)
    }
}

class ShoppingWidget : ListWidget(
    "shopping", "Einkaufszettel", "/tools/shopping/", "/tools/shopping/?add=1", "Der Zettel ist leer.",
)

class TasksWidget : ListWidget("tasks", "Aufgaben", "/tasks/", "/tasks/", "Alles erledigt.")

class EventsWidget : ListWidget("events", "Termine", "/calendar/", "/calendar/", "Keine Termine.")

object Widgets {
    private val all = listOf(ShoppingWidget(), TasksWidget(), EventsWidget())

    private fun ids(context: Context, widget: ListWidget) =
        AppWidgetManager.getInstance(context).getAppWidgetIds(ComponentName(context, widget.javaClass))

    fun placed(context: Context) = all.any { ids(context, it).isNotEmpty() }

    fun update(context: Context) {
        for (widget in all) {
            val ids = ids(context, widget)
            if (ids.isNotEmpty()) AppWidgetManager.getInstance(context).updateAppWidget(ids, views(context, widget))
        }
    }

    private fun views(context: Context, widget: ListWidget): RemoteViews {
        val items = Store.items(context, widget.kind)
        // Events are only the next ones, so their number says nothing
        val open = if (widget.kind == "events") 0 else items?.count { !it.done } ?: 0
        val views = RemoteViews(context.packageName, R.layout.widget)
        views.setTextViewText(R.id.title, if (open > 0) "${widget.title} · $open" else widget.title)
        views.setOnClickPendingIntent(R.id.title, openPage(context, widget.path))
        views.setOnClickPendingIntent(R.id.add, openPage(context, widget.addPath))
        views.setTextViewText(
            R.id.empty,
            when {
                Store.signedOut(context) -> "Tippe hier, um dich anzumelden."
                items == null -> "Noch nichts geladen. Tippe hier, um Lunora zu öffnen."
                else -> widget.emptyText
            },
        )
        views.setOnClickPendingIntent(R.id.empty, openPage(context, widget.path))
        views.setEmptyView(R.id.list, R.id.empty)

        val rows = RemoteViews.RemoteCollectionItems.Builder().setHasStableIds(true).setViewTypeCount(1)
        // All rows travel to the launcher in one message of limited size
        items.orEmpty().take(100).forEach { rows.addItem(it.id, row(context, widget, it)) }
        views.setRemoteAdapter(R.id.list, rows.build())
        // Mutable: the launcher adds the row's own address or extras. Explicit targets: the activity opens only
        // Lunora's own pages, the receiver is not exported.
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
        views.setPendingIntentTemplate(
            R.id.list,
            if (widget.kind == "events") {
                PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java).setAction(Intent.ACTION_VIEW), flags)
            } else {
                PendingIntent.getBroadcast(context, 0, Intent(context, TickReceiver::class.java), flags)
            },
        )
        return views
    }

    private fun row(context: Context, widget: ListWidget, item: Item) = RemoteViews(context.packageName, R.layout.row).apply {
        setImageViewResource(R.id.check, if (item.done) R.drawable.ic_done else R.drawable.ic_open)
        setContentDescription(R.id.check, if (item.done) "${item.title} wieder öffnen" else "${item.title} abhaken")
        setTextViewText(R.id.name, "${item.emoji} ${item.title}".trim())
        setInt(R.id.name, "setPaintFlags", Paint.ANTI_ALIAS_FLAG or if (item.done) Paint.STRIKE_THRU_TEXT_FLAG else 0)
        setColor(R.id.name, "setTextColor", if (item.done) R.color.muted else R.color.text)
        setTextViewText(R.id.detail, item.detail)
        setColor(R.id.detail, "setTextColor", if (item.overdue) R.color.danger else R.color.muted)
        setViewVisibility(R.id.detail, if (item.detail.isEmpty()) View.GONE else View.VISIBLE)
        if (widget.kind == "events") {
            // Nothing to tick: the row opens its event, and the text moves to where the circle was
            setViewVisibility(R.id.check, View.GONE)
            val side = (16 * context.resources.displayMetrics.density).toInt()
            setViewPadding(R.id.row, side, 0, side, 0)
            setOnClickFillInIntent(R.id.row, Intent().setData(Uri.parse("${BuildConfig.BASE_URL}/calendar/events/${item.id}/")))
            return@apply
        }
        val tick = Intent().putExtra("kind", Store.actionKind(widget.kind)).putExtra("id", item.id).putExtra("done", !item.done)
        // The whole row on the shopping list; only the circle for tasks, which vanish once ticked
        setOnClickFillInIntent(if (widget.kind == "shopping") R.id.row else R.id.check, tick)
    }

    private fun openPage(context: Context, path: String) = PendingIntent.getActivity(
        context, 0,
        Intent(context, MainActivity::class.java).setAction(Intent.ACTION_VIEW).setData(Uri.parse(BuildConfig.BASE_URL + path)),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
}

/** A tap on a row: shown at once, sent when there is a connection. */
class TickReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val kind = intent.getStringExtra("kind") ?: return
        Store.tick(context, kind, intent.getLongExtra("id", 0), intent.getBooleanExtra("done", true))
        Widgets.update(context)
        Sync.schedule(context)
    }
}
