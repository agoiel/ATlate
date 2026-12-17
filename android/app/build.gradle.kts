import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.manhwatranslator"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.manhwatranslator"
        minSdk = 26
        targetSdk = 35
        versionCode = 14
        versionName = "0.8.0"
        // только процессоры телефонов: офлайн-переводчик (ML Kit) везёт свой код под каждый процессор,
        // а x86 нужен лишь эмуляторам и почти не встречается в телефонах
        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    // BuildConfig.VERSION_NAME — номер версии в окне настроек берётся из сборки
    buildFeatures {
        buildConfig = true
    }

    // Ключ подписи читается из android/keystore.properties (локально) или переменных окружения (CI).
    // Сам файл ключа и пароли в репозиторий не коммитятся.
    val keystoreProps = Properties().apply {
        val f = rootProject.file("keystore.properties")
        if (f.isFile) f.inputStream().use { load(it) }
    }
    fun signingValue(prop: String, env: String): String? =
        keystoreProps.getProperty(prop)?.takeIf { it.isNotBlank() }
            ?: System.getenv(env)?.takeIf { it.isNotBlank() }

    val releaseStorePath = signingValue("storeFile", "ANDROID_KEYSTORE_PATH")
    val releaseStorePassword = signingValue("storePassword", "ANDROID_KEYSTORE_PASSWORD")
    val releaseKeyAlias = signingValue("keyAlias", "ANDROID_KEY_ALIAS")
    val releaseKeyPassword = signingValue("keyPassword", "ANDROID_KEY_PASSWORD")
    val hasReleaseSigning = !releaseStorePath.isNullOrBlank() &&
        !releaseStorePassword.isNullOrBlank() &&
        !releaseKeyAlias.isNullOrBlank() &&
        !releaseKeyPassword.isNullOrBlank()

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(releaseStorePath!!)
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        getByName("debug") {
            // Используется стандартный Android debug keystore
        }
        getByName("release") {
            isMinifyEnabled = false
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    // нативный код офлайн-переводчика хранится в APK сжатым: файл для скачивания почти вдвое меньше
    // (при установке Android распакует его сам)
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    // Распознавание текста ML Kit через сервисы Google Play (модели не входят в APK)
    // докачка модулей распознавания (ModuleInstallClient)
    implementation("com.google.android.gms:play-services-base:18.5.0")
    implementation("com.google.android.gms:play-services-mlkit-text-recognition:19.0.1")
    implementation("com.google.android.gms:play-services-mlkit-text-recognition-korean:16.0.1")
    implementation("com.google.android.gms:play-services-mlkit-text-recognition-japanese:16.0.1")
    implementation("com.google.android.gms:play-services-mlkit-text-recognition-chinese:16.0.1")
    // перевод без интернета на телефоне (модели языков скачиваются по кнопке, ~30 МБ каждая)
    implementation("com.google.mlkit:translate:17.0.3")
    // какой язык у текста на латинице — для офлайн-перевода «Латиницы» (модель в сервисах Google Play)
    implementation("com.google.android.gms:play-services-mlkit-language-id:17.0.0")
    // сканер QR-кода для синхронизации с ПК (через Google Play Services, без разрешения CAMERA)
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
