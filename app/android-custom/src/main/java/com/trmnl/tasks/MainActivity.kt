package com.trmnl.tasks

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.activity.enableEdgeToEdge
import androidx.core.content.FileProvider
import java.io.File

class ApkInstallBridge(private val activity: MainActivity) {
  @JavascriptInterface
  fun installApk(apkPath: String): String {
    val file = File(apkPath)
    if (!file.exists()) {
      return "missing_file"
    }

    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !activity.packageManager.canRequestPackageInstalls()) {
      activity.runOnUiThread {
        val permIntent = Intent(
          Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
          Uri.parse("package:${activity.packageName}")
        )
        permIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(permIntent)
      }
      return "permission_required"
    }

    activity.runOnUiThread {
      val uri = FileProvider.getUriForFile(
        activity,
        "${activity.packageName}.fileprovider",
        file
      )
      val intent = Intent(Intent.ACTION_VIEW).apply {
        setDataAndType(uri, "application/vnd.android.package-archive")
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
      }
      activity.startActivity(intent)
    }
    return "started"
  }

  @JavascriptInterface
  fun updateWidget(pendingCount: Int, topTask: String?, rankShort: String?) {
    val prefs = activity.getSharedPreferences(DelugiWidgetProvider.PREFS_NAME, Context.MODE_PRIVATE)
    prefs.edit()
      .putInt(DelugiWidgetProvider.KEY_COUNT, pendingCount.coerceAtLeast(0))
      .putString(DelugiWidgetProvider.KEY_TOP_TASK, topTask ?: "Все делюги порешаны!")
      .putString(DelugiWidgetProvider.KEY_RANK, rankShort ?: "Стажёр")
      .apply()
    activity.runOnUiThread {
      DelugiWidgetProvider.updateAll(activity)
    }
  }

  @JavascriptInterface
  fun consumeQuickAdd(): Boolean {
    return activity.consumePendingQuickAdd()
  }
}

class MainActivity : TauriActivity() {
  private var webViewRef: WebView? = null
  private var pendingQuickAdd: Boolean = false

  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge()
    super.onCreate(savedInstanceState)
    handleQuickAddIntent(intent, dispatchNow = false)
  }

  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    setIntent(intent)
    handleQuickAddIntent(intent, dispatchNow = true)
  }

  override fun onWebViewCreate(webView: WebView) {
    super.onWebViewCreate(webView)
    webViewRef = webView
    webView.addJavascriptInterface(ApkInstallBridge(this), "DelugiAndroid")
  }

  fun consumePendingQuickAdd(): Boolean {
    val v = pendingQuickAdd
    pendingQuickAdd = false
    return v
  }

  private fun handleQuickAddIntent(intent: Intent?, dispatchNow: Boolean) {
    val isQuickAdd = intent?.action == DelugiWidgetProvider.ACTION_QUICK_ADD ||
      intent?.getBooleanExtra(DelugiWidgetProvider.EXTRA_QUICK_ADD, false) == true
    if (!isQuickAdd) return
    if (dispatchNow && webViewRef != null) {
      webViewRef?.post {
        webViewRef?.evaluateJavascript("window.__delugiQuickAdd && window.__delugiQuickAdd()", null)
      }
    } else {
      pendingQuickAdd = true
    }
  }
}
