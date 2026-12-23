package com.trmnl.tasks

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

class DelugiWidgetProvider : AppWidgetProvider() {
  override fun onUpdate(
    context: Context,
    appWidgetManager: AppWidgetManager,
    appWidgetIds: IntArray
  ) {
    for (widgetId in appWidgetIds) {
      updateAppWidget(context, appWidgetManager, widgetId)
    }
  }

  companion object {
    const val PREFS_NAME = "delugi_widget"
    const val KEY_COUNT = "pending_count"
    const val KEY_TOP_TASK = "top_task"
    const val KEY_RANK = "rank_short"
    const val ACTION_QUICK_ADD = "com.trmnl.tasks.QUICK_ADD"
    const val EXTRA_QUICK_ADD = "quick_add"

    fun updateAll(context: Context) {
      val mgr = AppWidgetManager.getInstance(context)
      val ids = mgr.getAppWidgetIds(ComponentName(context, DelugiWidgetProvider::class.java))
      for (id in ids) {
        updateAppWidget(context, mgr, id)
      }
    }

    private fun updateAppWidget(
      context: Context,
      appWidgetManager: AppWidgetManager,
      appWidgetId: Int
    ) {
      val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
      val count = prefs.getInt(KEY_COUNT, 0)
      val topTask = prefs.getString(KEY_TOP_TASK, null) ?: "Откройте «Делюги»"
      val rankShort = prefs.getString(KEY_RANK, null) ?: "Кот-решала"

      val views = RemoteViews(context.packageName, R.layout.widget_delugi)
      views.setTextViewText(R.id.widgetTitle, "Делюги • $rankShort")
      views.setTextViewText(
        R.id.widgetCount,
        if (count == 0) "Всё порешано!" else "На сегодня: $count"
      )
      views.setTextViewText(R.id.widgetTopTask, topTask)

      val openIntent = Intent(context, MainActivity::class.java).apply {
        flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
      }
      val openPending = PendingIntent.getActivity(
        context,
        100,
        openIntent,
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
      )
      views.setOnClickPendingIntent(R.id.widgetRoot, openPending)

      val addIntent = Intent(context, MainActivity::class.java).apply {
        action = ACTION_QUICK_ADD
        putExtra(EXTRA_QUICK_ADD, true)
        flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
      }
      val addPending = PendingIntent.getActivity(
        context,
        101,
        addIntent,
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
      )
      views.setOnClickPendingIntent(R.id.widgetAddBtn, addPending)

      appWidgetManager.updateAppWidget(appWidgetId, views)
    }
  }
}
