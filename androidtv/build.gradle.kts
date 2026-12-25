plugins {
    id("com.android.application") version "9.5.3"
}

// The number of the release, "1.2.3", given by the workflow that publishes it.
val release = providers.gradleProperty("release").orNull
val keystore: String? = System.getenv("SPECTRE_ANDROID_KEYSTORE")

android {
    namespace = "dev.spectretv.android"
    compileSdk = 36
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "dev.spectretv.android"
        minSdk = 24
        targetSdk = 36
        versionName = release ?: "dev"
        versionCode = release?.let {
            val (major, minor, patch) = Regex("""(\d{1,4})\.(\d{1,2})\.(\d{1,2})""").matchEntire(it)?.destructured
                ?: error("A release is numbered like 1.2.3, not $it")
            major.toInt() * 10_000 + minor.toInt() * 100 + patch.toInt()
        } ?: 1
    }

    signingConfigs {
        if (keystore != null) create("release") {
            storeFile = file(keystore)
            storePassword = System.getenv("SPECTRE_ANDROID_PASSWORD")
            keyAlias = "spectre"
            keyPassword = System.getenv("SPECTRE_ANDROID_PASSWORD")
        }
    }

    buildTypes {
        release {
            // Without the project's key, a release you build yourself carries your own debug key.
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions.unitTests {
        isReturnDefaultValues = true        // Media3 asks Android small things, such as TextUtils.isEmpty.
        isIncludeAndroidResources = true    // MainActivityTest starts the app itself.
    }
}

dependencies {
    implementation("androidx.media3:media3-exoplayer:1.11.2")
    implementation("androidx.media3:media3-exoplayer-hls:1.11.2")
    implementation("androidx.webkit:webkit:1.18.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.18.1")
    testImplementation("org.json:json:20261213")    // The one of android.jar is empty outside a device.
}
