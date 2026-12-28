// Lunora for Android: the website in a WebView plus home screen widgets (see README.md).
// AGP 9 compiles Kotlin itself (built-in Kotlin), no kotlin-android plugin needed.
plugins {
    id("com.android.application") version "9.2.1"
}

// Version = number of commits, so every release installs over the previous one. Without git: 1.
val commits = runCatching {
    providers.exec { commandLine("git", "rev-list", "--count", "HEAD") }.standardOutput.asText.get().trim().toInt()
}.getOrDefault(1)

android {
    namespace = "de.yfserver.lunora"
    compileSdk = 36
    defaultConfig {
        applicationId = "de.yfserver.lunora"
        minSdk = 31
        targetSdk = 36
        versionCode = commits
        versionName = "1.0.$commits"
        // Another server for a local test: gradlew assembleDebug -PlunoraUrl=http://localhost:8000
        val url = providers.gradleProperty("lunoraUrl").getOrElse("https://lunora.yfserver.de")
        buildConfigField("String", "BASE_URL", "\"${url.trimEnd('/')}\"")
    }
    buildFeatures { buildConfig = true }
    // Release key from the environment; release builds without it stay unsigned.
    signingConfigs {
        System.getenv("ANDROID_KEYSTORE_PATH")?.takeIf { it.isNotBlank() }?.let { path ->
            create("release") {
                storeFile = file(path)
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
            }
        }
    }
    buildTypes {
        debug { applicationIdSuffix = ".debug" }
        release { signingConfig = signingConfigs.findByName("release") }
        // "Lunora-Dev": the release build for the dev instance, installs next to Lunora (name and icon: src/dev/)
        create("dev") {
            initWith(getByName("release"))
            applicationIdSuffix = ".dev"
            versionNameSuffix = "-dev"
            buildConfigField("String", "BASE_URL", "\"https://lunora-dev.yfserver.de\"")
        }
    }
}

dependencies {
    // Messages from the page and a script at document start, both limited to Lunora's own origin
    implementation("androidx.webkit:webkit:1.12.1")
}
