package com.orlikalabs.microreview

import android.app.AppOpsManager
import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.media.AudioManager
import android.os.Build
import android.os.PowerManager
import android.os.Process
import android.provider.Settings
import java.time.ZonedDateTime

/** The phone's state as far as cards are concerned: may one interrupt now, and what the monitor is allowed to see. */
object FocusState {

    /** Why no card may interrupt now ([Interruptions.Reason]), or null. */
    fun pauseReason(context: Context, now: Long = System.currentTimeMillis()): Interruptions.Reason? {
        val time = ZonedDateTime.now()
        return Interruptions.reason(
            snoozed = snoozeHolds(context, now),
            quietHours = QuietTime.isQuiet(FocusSettings.quietHours(context), time.hour * 60 + time.minute),
            doNotDisturb = FocusSettings.pauseOnDoNotDisturb(context) && isDoNotDisturbOn(context),
            inCall = FocusSettings.pauseInCall(context) && isInCall(context),
            bluetooth = bluetoothPause(context),
            pcInUse = PcActivity.isInUse(context, now),
        )
    }

    private fun bluetoothPause(context: Context): Boolean =
        FocusSettings.pauseOnBluetooth(context) && BluetoothState.isConnected(context)

    /**
     * Whether the gate is lifted for now: while connected to Bluetooth or the PC is in use (if chosen), and during a snooze
     * only with "snooze also lifts the gate".
     * Quiet hours and Do Not Disturb don't lift it: they are about not being interrupted, and the gate only answers
     * the user's own tap on an app.
     */
    fun gatePaused(context: Context, now: Long = System.currentTimeMillis()): Boolean =
        bluetoothPause(context) ||
            PcActivity.isInUse(context, now) ||
            (FocusSettings.snoozeLiftsGate(context) && snoozeHolds(context, now))

    private fun minuteOfDay(): Int = ZonedDateTime.now().let { it.hour * 60 + it.minute }

    private fun snoozeHolds(context: Context, now: Long): Boolean =
        QuietTime.snoozeHolds(FocusSettings.snoozeUntil(context), now, minuteOfDay())

    /** Whether a snooze can be started now (not from midnight to 8:00). */
    fun canSnooze(): Boolean = !QuietTime.snoozeBlocked(minuteOfDay())

    /** No popup and no gate until the cooldown after a passed gate ends ([GateRules.COOLDOWN_MS]). */
    fun inCooldown(context: Context, now: Long = System.currentTimeMillis()): Boolean =
        GateRules.inCooldown(FocusSettings.cooldownUntil(context), now)

    fun snooze(context: Context, minutes: Int, now: Long = System.currentTimeMillis()) {
        if (!canSnooze()) return
        FocusSettings.setSnoozeUntil(context, QuietTime.snoozeFor(minutes, now))
    }

    fun snoozeUntilMorning(context: Context) {
        if (!canSnooze()) return
        FocusSettings.setSnoozeUntil(context, QuietTime.untilMorning(ZonedDateTime.now(), FocusSettings.morningMinute(context)))
    }

    fun resume(context: Context) {
        FocusSettings.setSnoozeUntil(context, 0)
    }

    private fun isDoNotDisturbOn(context: Context): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val filter = manager.currentInterruptionFilter
        return filter != NotificationManager.INTERRUPTION_FILTER_ALL && filter != NotificationManager.INTERRUPTION_FILTER_UNKNOWN
    }

    private fun isInCall(context: Context): Boolean {
        val audio = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
        return when (audio.mode) {
            AudioManager.MODE_IN_CALL, AudioManager.MODE_IN_COMMUNICATION, AudioManager.MODE_RINGTONE -> true
            else -> false
        }
    }

    /** Whether the screen is on and the phone unlocked: only then is a card actually seen. */
    fun isInUse(context: Context): Boolean {
        val power = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        val keyguard = context.getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        return power.isInteractive && !keyguard.isKeyguardLocked
    }

    /** "Usage access": lets the monitor see which app is in front. Granted by the user in the system settings. */
    fun hasUsageAccess(context: Context): Boolean {
        val appOps = context.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            appOps.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
        } else {
            @Suppress("DEPRECATION")
            appOps.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
        }
        return mode == AppOpsManager.MODE_ALLOWED
    }

    /** "Display over other apps": lets the gate and a full-screen card open over the app in front. */
    fun canOpenOverApps(context: Context): Boolean = Settings.canDrawOverlays(context)
}
