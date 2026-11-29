package com.potential.shell

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.util.Log

/**
 * 扩展通知的宿主实现。
 *
 * 为什么放在 Kotlin 而不是 Python：构造一条通知需要 channel、smallIcon、
 * PendingIntent、Android 13+ 的权限判断四件事，在 Python 里拼这些 Java 对象
 * 要写三十行且容易漏 flag。这里三十行 Kotlin 就完了，Python 侧只有一个
 * Notifier.show(extId, title, body, tag)。
 *
 * 点击通知打开对应扩展页，靠 potential://ext/<id> 这个隐式约定，
 * 由 MainActivity 解析。
 */
object Notifier {

    private const val TAG = "Notifier"
    private const val CHANNEL_ID = "potential.ext"
    private const val CHANNEL_NAME = "扩展通知"

    @Volatile
    private var appCtx: Context? = null

    @JvmStatic
    fun init(ctx: Context) {
        appCtx = ctx.applicationContext
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val ch = NotificationChannel(
                CHANNEL_ID, CHANNEL_NAME, NotificationManager.IMPORTANCE_DEFAULT
            ).apply {
                description = "扩展发出的提醒"
                setShowBadge(true)
            }
            nm.createNotificationChannel(ch)
        }
    }

    @JvmStatic
    fun show(extId: String, title: String, body: String, tag: String): Boolean {
        val ctx = appCtx ?: return false
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        val open = Intent(ctx, MainActivity::class.java).apply {
            data = Uri.parse("potential://ext/$extId")
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val pi = PendingIntent.getActivity(
            ctx,
            extId.hashCode(),
            open,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(ctx, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(ctx)
        }

        val n = builder
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(Notification.BigTextStyle().bigText(body))
            .setSmallIcon(R.drawable.ic_notify)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()

        return try {
            val key = tag.ifEmpty { extId }
            nm.notify(key, extId.hashCode(), n)
            true
        } catch (t: Throwable) {
            // 权限被拒、渠道被关、厂商限制都可能走到这里。
            // 通知失败不该让扩展的 handler 崩掉，返回 false 让它自己决定要不要记日志。
            Log.w(TAG, "notify failed: $extId", t)
            false
        }
    }

    @JvmStatic
    fun cancel(extId: String, tag: String) {
        val ctx = appCtx ?: return
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        try {
            nm.cancel(tag.ifEmpty { extId }, extId.hashCode())
        } catch (t: Throwable) {
            Log.w(TAG, "cancel failed: $extId", t)
        }
    }
}
