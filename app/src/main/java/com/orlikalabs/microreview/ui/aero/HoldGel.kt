package com.orlikalabs.microreview.ui.aero

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

/**
 * A gel that must be held for [holdMs] to act: it fills while held, empties if let go early. Instant when [holdMs] is
 * 0. Friction for what shouldn't be too easy. [bar]: a thin progress bar under it.
 */
@Composable
fun HoldGel(text: String, holdMs: Long, onDone: () -> Unit, modifier: Modifier = Modifier, tone: GelTone = GelTone.GOLD, bar: Boolean = false) {
    if (holdMs <= 0L) {
        GelButton(text, onDone, modifier, tone = tone, compact = true)
        return
    }
    val charge = remember { Animatable(0f) }
    val scope = rememberCoroutineScope()
    var fired by remember { mutableStateOf(false) }
    Column(modifier) {
    Box {
        GelButton(text, {}, Modifier.fillMaxWidth(), tone = tone, compact = true, charge = charge.value.coerceAtMost(0.999f))
        Box(
            Modifier
                .matchParentSize()
                .pointerInput(holdMs) {
                    awaitEachGesture {
                        awaitFirstDown()
                        val job = scope.launch {
                            charge.animateTo(1f, tween(holdMs.toInt(), easing = LinearEasing))
                            if (!fired) {
                                fired = true
                                onDone()
                            }
                        }
                        waitForUpOrCancellation()
                        if (charge.value < 1f) {
                            job.cancel()
                            scope.launch { charge.animateTo(0f, tween(250)) }
                        }
                    }
                },
        )
    }
    if (bar) {
        Box(Modifier.fillMaxWidth().padding(top = 6.dp).height(4.dp).clip(RoundedCornerShape(2.dp)).background(androidx.compose.ui.graphics.Color.White.copy(alpha = 0.35f))) {
            Box(Modifier.fillMaxWidth(charge.value.coerceIn(0f, 1f)).height(4.dp).background(androidx.compose.ui.graphics.Color(0xFFE0A030)))
        }
    }
    }
}
