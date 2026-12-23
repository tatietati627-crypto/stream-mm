package plus.ikino.tv

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.SessionStore
import plus.ikino.tv.ui.TvAppRoot
import plus.ikino.tv.ui.theme.KinoTvTheme

class MainActivity : ComponentActivity() {

    private lateinit var sessionStore: SessionStore
    private lateinit var apiClient: KinoApiClient

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        WindowCompat.setDecorFitsSystemWindows(window, false)
        hideSystemBars()
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val app = application as KinoTvApp
        sessionStore = SessionStore(applicationContext)
        apiClient = KinoApiClient(
            baseUrl = BuildConfig.API_BASE_URL,
            baseClient = app.okHttpClient,
            sessionStore = sessionStore
        )

        setContent {
            KinoTvTheme {
                TvAppRoot(
                    apiClient = apiClient,
                    sessionStore = sessionStore
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        hideSystemBars()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            hideSystemBars()
        }
    }

    private fun hideSystemBars() {
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        controller.systemBarsBehavior =
            WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller.hide(WindowInsetsCompat.Type.systemBars())
    }
}
