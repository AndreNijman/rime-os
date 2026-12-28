package com.rimeos.remote.phone

import android.app.Activity
import android.os.Bundle
import android.widget.ScrollView
import android.widget.TextView
import com.rimeos.remote.R

/**
 * What Health Connect opens when a person asks why this app wants health
 * readings. Plain text and no input, and nothing of the app behind it: this
 * can be opened while the app is locked.
 */
class HealthWhyActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val text = TextView(this).apply {
            setText(R.string.health_why)
            textSize = 18f
            val edge = (24 * resources.displayMetrics.density).toInt()
            setPadding(edge, edge, edge, edge)
        }
        setContentView(ScrollView(this).apply {
            fitsSystemWindows = true
            addView(text)
        })
    }
}
