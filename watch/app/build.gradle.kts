plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.google.protobuf")
}

android {
    namespace = "dev.homelab"
    compileSdk = 34

    defaultConfig {
        applicationId = "dev.homelab"
        minSdk = 30 // Wear OS 3+ (Galaxy Watch 4 and newer, Watch Ultra)
        targetSdk = 34
        versionCode = 28
        versionName = "2.26"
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
    // BUILD-08: generated lite protobuf classes never read the schema files from protobuf jars.
    packagingOptions {
        resources {
            excludes += "google/protobuf/**.proto"
        }
    }
    lint {
        // Known false-positive: a transitive of play-services-location trips this, but activity-compose
        // 1.9.2 already guarantees a modern androidx.fragment at runtime. The code is correct.
        disable += "InvalidFragmentVersionForActivityResult"
    }
}

// Meshtastic protobufs (only the files mesh.proto needs, copied from the T1000 Companion app's
// app/src/main/proto), generated as the small "lite" runtime: the watch talks to a T1000-E directly over
// Bluetooth when the phone and server are out of reach (MeshBle.kt).
protobuf {
    protoc { artifact = "com.google.protobuf:protoc:3.25.5" }
    generateProtoTasks {
        all().forEach { task ->
            task.builtins { create("java") { option("lite") } }
        }
    }
}

dependencies {
    implementation("com.google.protobuf:protobuf-javalite:3.25.5")
    // Deliberately small: HttpURLConnection + org.json for the home Wi-Fi; OkHttp only for tunnel
    // calls, so a fresh tunnel name the carrier DNS can't see yet resolves via DoH (see Doh.kt).
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation(platform("androidx.compose:compose-bom:2024.09.02"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.6")
    implementation("androidx.wear.compose:compose-material:1.4.0")
    implementation("androidx.wear.compose:compose-foundation:1.4.0")
    implementation("androidx.wear.compose:compose-navigation:1.4.0")
    implementation("androidx.wear:wear-input:1.1.0")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    // Find-my-watch: fused location for low-power position fixes.
    implementation("com.google.android.gms:play-services-location:21.3.0")
    // Tile + watch-face complication
    implementation("androidx.wear.tiles:tiles:1.4.1")
    implementation("androidx.wear.protolayout:protolayout:1.2.1")
    implementation("androidx.wear.protolayout:protolayout-material:1.2.1")
    implementation("androidx.wear.watchface:watchface-complications-data-source-ktx:1.2.1")
    implementation("androidx.concurrent:concurrent-futures:1.2.0")
    // "Open on phone" for web apps
    implementation("androidx.wear:wear-remote-interactions:1.0.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303") // org.json is a stub in local unit tests
}
