plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "dev.homelab.phone"
    compileSdk = 34

    defaultConfig {
        applicationId = "dev.homelab.phone"
        // TestMode side-by-side install (owner, 2026-11-21): "Name the app diferentely for now so i can keep
        // both on the phone." Setting these env vars gives the APK a DIFFERENT applicationId + label, so Android
        // treats it as a separate app and both the old and the new one stay installed. Unset = normal build.
        val suffix = System.getenv("HOMELAB_APP_SUFFIX")
        if (!suffix.isNullOrBlank()) applicationId = "$applicationId.$suffix"
        val label = System.getenv("HOMELAB_APP_LABEL")
        if (!label.isNullOrBlank()) resValue("string", "app_name", "\"$label\"")
        minSdk = 26
        targetSdk = 34
        versionCode = 194
        versionName = "4.02"
    }

    signingConfigs {
        // Your own release key, from the environment (local builds or CI secrets). Without it the
        // debug key signs, as before. Keep using ONE key: Android only updates an app signed by the same key.
        val ks = System.getenv("HOMELAB_KEYSTORE")
        if (!ks.isNullOrBlank()) {
            create("release") {
                storeFile = file(ks)
                storePassword = System.getenv("HOMELAB_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("HOMELAB_KEY_ALIAS")
                keyPassword = System.getenv("HOMELAB_KEY_PASSWORD")?.takeIf { it.isNotBlank() } ?: System.getenv("HOMELAB_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
    }
    // Robolectric: lets JVM tests call real android.text.Html (book parsing tests)
    testOptions {
        unitTests.isIncludeAndroidResources = true
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.09.02"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.6")
    implementation("androidx.navigation:navigation-compose:2.8.0")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("androidx.webkit:webkit:1.11.0")
    // 2026-11-30 (owner: Tor browser as a real phone browser, engine "Both"): Tor inside the app when the server's
    // Tor proxy isn't reachable. Phone only - lite excludes TorBrowser.kt.
    // 0.4.9.5: the newest release that compiles against SDK 34 (0.4.9.5.1+ need compileSdk 36-37). Its Java
    // classes don't need Kotlin; excluding its kotlin-stdlib 2.3 keeps our Kotlin 2.0.20 build working.
    implementation("info.guardianproject:tor-android:0.4.9.5") { exclude(group = "org.jetbrains.kotlin") }
    implementation("info.guardianproject:jtorctl:0.4.5.7")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // SSH client for the in-app terminal (BSD licence); its bytes go through the agent's encrypted relay.
    implementation("com.github.mwiede:jsch:0.2.20")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    // Native movie and music player (Apache-2.0); the file is read from the server in pieces over the encrypted channel
    implementation("androidx.media3:media3-exoplayer:1.4.1")
    implementation("androidx.media3:media3-ui:1.4.1")

    // UnifiedPush (F1): push alerts through a distributor app such as ntfy, no Google (Apache-2.0)
    implementation("org.unifiedpush.android:connector:3.0.10")
    // 2026-12-19 password manager: suggestions in the keyboard's bar (Android 11+), and reading a 2FA QR from a photo
    implementation("androidx.autofill:autofill:1.1.0")
    implementation("com.google.zxing:core:3.5.3")
    // 2026-12-19: installs baseline-prof.txt on the phone, so the first starts after an update are as fast as later ones
    implementation("androidx.profileinstaller:profileinstaller:1.3.1")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    testImplementation("org.robolectric:robolectric:4.13")
}
