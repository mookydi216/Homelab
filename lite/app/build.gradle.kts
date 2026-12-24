// Small separate installs (R15): the Books reader only, Claude chat only, the Notes app, or the private Local AI chat.
// Same pairing, same code as the phone app (its sources are compiled in), but only one tool on screen and its own app icon and name.
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

val phone = "../../phone/app/src/main"

android {
    namespace = "dev.homelab.phone"   // the shared sources live in this package
    compileSdk = 34

    defaultConfig {
        minSdk = 26
        targetSdk = 34
        versionCode = 106
        versionName = "2.03"
    }

    flavorDimensions += "tool"
    productFlavors {
        create("books") {
            dimension = "tool"
            applicationId = "dev.homelab.books"
            resValue("string", "app_name", "Homelab Books")
            buildConfigField("String", "TOOL", "\"reader\"")
        }
        create("notes") {
            dimension = "tool"
            applicationId = "dev.homelab.notes"
            resValue("string", "app_name", "Homelab Notes")
            buildConfigField("String", "TOOL", "\"notes\"")
        }
        create("gallery") {
            dimension = "tool"
            applicationId = "dev.homelab.gallery"
            resValue("string", "app_name", "Homelab Gallery")
            buildConfigField("String", "TOOL", "\"gallery\"")
        }
        create("claude") {
            dimension = "tool"
            applicationId = "dev.homelab.claude"
            resValue("string", "app_name", "Homelab Claude")
            buildConfigField("String", "TOOL", "\"chat\"")
        }
        // Owner request 2026-11-22: the full app's Local AI chat page as its own small install.
        create("localai") {
            dimension = "tool"
            applicationId = "dev.homelab.localai"
            resValue("string", "app_name", "Homelab Local AI")
            buildConfigField("String", "TOOL", "\"localai\"")
        }
        // Owner request 2026-11-23: music, and films/series/anime/YouTube, as their own small installs.
        create("music") {
            dimension = "tool"
            applicationId = "dev.homelab.music"
            resValue("string", "app_name", "Homelab Music")
            buildConfigField("String", "TOOL", "\"music\"")
        }
        create("video") {
            dimension = "tool"
            applicationId = "dev.homelab.video"
            resValue("string", "app_name", "Homelab Video")
            buildConfigField("String", "TOOL", "\"video\"")
        }
    }

    sourceSets.getByName("main") {
        java.srcDirs("$phone/java")
        res.srcDirs("$phone/res")
        assets.srcDirs("$phone/assets")
    }

    signingConfigs {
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
            // HL_DEBUGGABLE=1 only for testing a shrunk build on the emulator; published builds never set it
            isDebuggable = System.getenv("HL_DEBUGGABLE") == "1"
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
    kotlinOptions { jvmTarget = "17" }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    // BUILD-08: the whole phone res tree is shared into the mini apps, so unused protobuf schemas ride along;
    // the mini apps never read them, so keep them out of the APK payload.
    packagingOptions {
        resources {
            excludes += "google/protobuf/**.proto"
        }
    }
}

// The phone app's own MainActivity is replaced by LiteActivity.
tasks.withType<org.jetbrains.kotlin.gradle.tasks.KotlinCompile>().configureEach {
    exclude { it.file.path.replace("\\", "/").contains("/phone/app/src/main/java/") && it.file.name in setOf("MainActivity.kt", "TorBrowser.kt") }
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
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.github.mwiede:jsch:0.2.20")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    // Native movie and music player (Apache-2.0); the file is read from the server in pieces over the encrypted channel
    implementation("androidx.media3:media3-exoplayer:1.4.1")
    implementation("androidx.media3:media3-ui:1.4.1")
    implementation("org.unifiedpush.android:connector:3.0.10")
}
