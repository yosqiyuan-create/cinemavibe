import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.urushihara.cinemavibe"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.urushihara.cinemavibe"
        minSdk = 26
        targetSdk = 36
        versionCode = 4
        versionName = "1.3.0"
    }
    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    // Mac / Windows 版と同じ配置データ・パターン集をそのまま同梱する（データは1か所で管理）
    sourceSets["main"].assets.srcDir("../../cinemavibe/default_data")
}

dependencies {
    // bHaptics 公式 Android SDK（AAR）。リポジトリには含めず scripts/fetch_bhaptics_android_sdk.sh で libs/ に取得する。
    // 無くてもビルドでき、その場合「公式 SDK」ルートは使えない旨を画面に表示する（BLE 実験ルートは使える）。
    implementation(fileTree(mapOf("dir" to "libs", "include" to listOf("*.aar"))))
    // 画面・動画再生は Android 標準部品だけで作っている（追加ライブラリなし）
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}
