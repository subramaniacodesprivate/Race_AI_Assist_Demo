package com.vdvc.voice

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.launch

/**
 * Phone UI: paste the configuration, sign in (password + TOTP), then Talk / Stop.
 * The same session can be started from the Android Auto screen.
 */
class MainActivity : AppCompatActivity() {
    private lateinit var root: LinearLayout
    private lateinit var status: TextView
    private lateinit var levels: TextView
    private lateinit var transcript: TextView
    private lateinit var tool: TextView
    private lateinit var talk: Button
    private var step: CognitoAuth.Step? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(40, 40, 40, 40) }
        val scroll = ScrollView(this).apply { addView(root) }
        setContentView(scroll)
        // Android 15 draws apps edge to edge: keep content clear of the status bar, navigation bar and keyboard.
        ViewCompat.setOnApplyWindowInsetsListener(scroll) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout() or WindowInsetsCompat.Type.ime())
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        requestPermissionsIfNeeded()
        render()
    }

    private fun requestPermissionsIfNeeded() {
        val wanted = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) wanted += Manifest.permission.POST_NOTIFICATIONS
        if (Build.VERSION.SDK_INT >= 31) wanted += Manifest.permission.BLUETOOTH_CONNECT
        val missing = wanted.filter { ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), 1)
    }

    private fun heading(text: String) = TextView(this).apply { this.text = text; textSize = 20f; setTypeface(typeface, Typeface.BOLD); setPadding(0, 24, 0, 8) }
    private fun label(text: String) = TextView(this).apply { this.text = text; textSize = 15f; setPadding(0, 6, 0, 6) }
    private fun input(hint: String, type: Int = InputType.TYPE_CLASS_TEXT) = EditText(this).apply { this.hint = hint; inputType = type }
    private fun button(text: String, onClick: () -> Unit) = Button(this).apply { this.text = text; setOnClickListener { onClick() } }

    private fun render() {
        root.removeAllViews()
        root.addView(heading("VDVC Voice"))
        val cfg = AppConfig.load(this)
        val auth = VoiceHub.auth(this)
        when {
            cfg == null -> renderConfig()
            auth == null || !auth.signedIn -> renderSignIn(auth!!)
            else -> renderSession(cfg)
        }
    }

    private fun renderConfig() {
        root.addView(label("1. In AWS CloudShell run: make app-config\n2. Copy the JSON line to this phone and paste it here."))
        val text = input("{\"region\": …}", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE).apply { minLines = 4 }
        root.addView(text)
        root.addView(button("Save configuration") {
            try {
                AppConfig.save(this, AppConfig.parse(text.text.toString()))
                render()
            } catch (e: Exception) {
                toast("Invalid configuration: ${e.message}")
            }
        })
    }

    private fun renderSignIn(auth: CognitoAuth) {
        val s = step
        val info = label("")
        when (s) {
            null, CognitoAuth.Step.Done -> {
                root.addView(label("Sign in with the user created by: make user EMAIL=…"))
                val user = input("e-mail", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
                val pw = input("password", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
                root.addView(user); root.addView(pw)
                root.addView(button("Sign in") { run(info) { auth.signIn(user.text.toString().trim(), pw.text.toString()) } })
            }
            is CognitoAuth.Step.Mfa -> {
                root.addView(label("Enter the 6-digit code from your authenticator app."))
                val code = input("123456", InputType.TYPE_CLASS_NUMBER)
                root.addView(code)
                root.addView(button("Verify") { run(info) { auth.answerMfa(s, code.text.toString()) } })
            }
            is CognitoAuth.Step.NewPassword -> {
                root.addView(label("Choose a new password (12+ characters, upper and lower case, digit, symbol)."))
                val pw = input("new password", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
                root.addView(pw)
                root.addView(button("Set password") { run(info) { auth.answerNewPassword(s, pw.text.toString()) } })
            }
            is CognitoAuth.Step.MfaSetup -> {
                root.addView(label("Set up TOTP: add this key to an authenticator app (Google Authenticator, Microsoft Authenticator, …), account VDVC:"))
                root.addView(TextView(this).apply { text = s.secret; textSize = 18f; setTextIsSelectable(true); typeface = Typeface.MONOSPACE })
                val code = input("code from the app", InputType.TYPE_CLASS_NUMBER)
                root.addView(code)
                root.addView(button("Verify") { run(info) { auth.answerMfaSetup(s, code.text.toString()) } })
            }
        }
        root.addView(info)
        root.addView(button("Change configuration") { getSharedPreferences("vdvc_config", MODE_PRIVATE).edit().remove("config_json").apply(); step = null; render() })
    }

    private fun run(info: TextView, block: suspend () -> CognitoAuth.Step) {
        info.text = "…"
        lifecycleScope.launch {
            try {
                step = block()
                if (step == CognitoAuth.Step.Done) step = null
                render()
            } catch (e: Exception) {
                info.text = e.message ?: e.javaClass.simpleName
            }
        }
    }

    private fun renderSession(cfg: AppConfig) {
        status = label("")
        levels = label("").apply { typeface = Typeface.MONOSPACE }
        tool = label("")
        transcript = label("")
        talk = button("Talk") { toggle() }.apply { textSize = 22f; minHeight = 180 }
        root.addView(talk)
        root.addView(status)
        root.addView(heading("Vehicle"))
        root.addView(levels)
        root.addView(heading("Last tool call"))
        root.addView(tool)
        val text = input("type a command instead of speaking")
        root.addView(text)
        root.addView(button("Send text") {
            if (!VoiceHub.sendText(text.text.toString())) toast("Start a session first (Talk)") else text.setText("")
        })
        root.addView(heading("Conversation"))
        root.addView(transcript)
        root.addView(label("Region ${cfg.region} · client ${AppConfig.clientId(this)}").apply { textSize = 12f })
        root.addView(button("Sign out") {
            VoiceHub.stop(this)
            VoiceHub.auth(this)?.signOut()
            render()
        })
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                VoiceHub.state.collect { show(it) }
            }
        }
    }

    private fun show(s: VoiceHub.State) {
        if (!::status.isInitialized) return
        val active = s.status == VoiceHub.Status.CONNECTING || s.status == VoiceHub.Status.LISTENING
        talk.text = if (active) "Stop" else "Talk"
        status.text = "${s.status.name.lowercase()}${if (s.detail.isNotEmpty()) " – ${s.detail}" else ""}"
        levels.text = "${if (s.vehicleOnline) "online" else "vehicle offline"}\n${VoiceHub.levelsShort(s.levels)}" +
            (s.pendingConfirmation?.let { "\nwaiting for 'confirm': $it" } ?: "")
        tool.text = s.lastTool.ifEmpty { "–" }
        transcript.text = s.transcript.takeLast(12).joinToString("\n") { "${if (it.role == "USER") "You" else "Jarvis"}: ${it.text}" }
        tool.visibility = View.VISIBLE
    }

    private fun toggle() {
        val st = VoiceHub.state.value.status
        if (st == VoiceHub.Status.CONNECTING || st == VoiceHub.Status.LISTENING) {
            VoiceHub.stop(this)
        } else {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                requestPermissionsIfNeeded()
                toast("Allow the microphone first")
                return
            }
            VoiceHub.start(this)
        }
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
}
