package com.orlikalabs.microreview

import android.content.Context
import android.net.Uri
import org.json.JSONObject

/**
 * The exercise and habit history kept by earlier builds. The features are gone but what they stored stays on the
 * phone; this saves it to a file of the user's choosing.
 */
object HistoryExport {
    private val FILES = listOf("move", "move_log", "life", "life_state").map { "com.orlikalabs.microreview.$it" }

    fun hasData(context: Context): Boolean = FILES.any { prefs(context, it).all.isNotEmpty() }

    fun write(context: Context, uri: Uri): Boolean = try {
        val all = JSONObject()
        FILES.forEach { all.put(it, JSONObject(prefs(context, it).all)) }
        context.contentResolver.openOutputStream(uri, "wt")!!.use { it.write(all.toString(2).toByteArray()) }
        true
    } catch (e: Exception) {
        FocusLog.i(context, "history export failed: $e")
        false
    }

    private fun prefs(context: Context, name: String) = context.getSharedPreferences(name, Context.MODE_PRIVATE)
}
