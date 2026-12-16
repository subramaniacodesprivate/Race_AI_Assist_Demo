plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.vdvc.voice"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.vdvc.voice"
        minSdk = 26
        targetSdk = 35
        versionCode = 3
        versionName = "2.0.1"
    }

    signingConfigs {
        // Fixed demo key (committed on purpose): every CI build gets the same signature, so a new
        // APK installs over the old one without uninstalling. Sideload/demo use only, never for a store.
        create("demo") {
            storeFile = file("vdvc-demo.keystore")
            storePassword = "vdvc-demo-only"
            keyAlias = "vdvc-demo"
            keyPassword = "vdvc-demo-only"
        }
    }

    buildTypes {
        debug {
            signingConfig = signingConfigs.getByName("demo")
            // The debug build is what you sideload for the demo (Android Auto "Unknown sources").
            isMinifyEnabled = false
        }
        release {
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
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
        buildConfig = true
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
    packaging {
        resources.excludes += setOf("META-INF/AL2.0", "META-INF/LGPL2.1")
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.8.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-service:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // Prebuilt Google WebRTC (org.webrtc.*) for Android
    implementation("io.getstream:stream-webrtc-android:1.3.10")
    // Android Auto: Car App Library (templates on the car screen)
    implementation("androidx.car.app:app:1.4.0")

    testImplementation("junit:junit:4.13.2")
}
