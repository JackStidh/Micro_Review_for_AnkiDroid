package com.orlikalabs.microreview

import android.app.PendingIntent
import android.content.Context
import android.content.Intent

/** The button of the monitor's notification ([UsageMonitorService]): resume after a snooze. Sent to [NotificationReceiver]. */
object FocusActions {
    const val ACTION_RESUME = "ACTION_FOCUS_RESUME"

    /** What [action] does, or null if it isn't this button. */
    fun task(action: String): ((Context) -> Unit)? = when (action) {
        ACTION_RESUME -> { context ->
            FocusState.resume(context)
            UsageMonitorService.refreshNotification(context)
        }
        else -> null
    }

    fun intent(context: Context, action: String): PendingIntent {
        val intent = Intent(context, NotificationReceiver::class.java).setAction(action).addFlags(Intent.FLAG_RECEIVER_FOREGROUND)
        return PendingIntent.getBroadcast(context, 0, intent, PendingIntent.FLAG_IMMUTABLE)
    }
}
