plugins {
  id("com.android.application")
  id("org.jetbrains.kotlin.android")
}

android {
  namespace = "it.openpilot.observer"
  compileSdk = 34
  defaultConfig {
    applicationId = "it.openpilot.observer"
    minSdk = 26
    targetSdk = 34
    versionCode = (project.findProperty("versionCode") as String? ?: "1").toInt()
    versionName = (project.findProperty("versionName") as String?)?.takeIf { it.isNotBlank() }
      ?: ("0.1." + (project.findProperty("versionCode") as String? ?: "0"))
  }
  // Firma stabile: la chiave NON e' nel repo. In CI arriva da secrets (OBSERVER_KEYSTORE_BASE64 decodificato in un file);
  // senza variabili si usa la chiave di debug locale, e gli aggiornamenti tra build di macchine diverse non si installano.
  val keystorePath = System.getenv("OBSERVER_KEYSTORE_FILE")
  val stableSigning = if (!keystorePath.isNullOrBlank() && file(keystorePath).exists()) {
    signingConfigs.create("observer") {
      storeFile = file(keystorePath)
      storePassword = System.getenv("OBSERVER_KEYSTORE_PASSWORD")
      keyAlias = System.getenv("OBSERVER_KEY_ALIAS")
      keyPassword = System.getenv("OBSERVER_KEY_PASSWORD")
    }
  } else null
  buildTypes {
    release { isMinifyEnabled = false }
    debug { if (stableSigning != null) signingConfig = stableSigning }
  }
  compileOptions {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
  }
  kotlinOptions { jvmTarget = "17" }
  androidResources { noCompress += "onnx" }
  packaging { jniLibs.useLegacyPackaging = false }
}

dependencies {
  implementation("androidx.core:core-ktx:1.13.1")
  implementation("androidx.appcompat:appcompat:1.7.0")
  implementation("androidx.camera:camera-core:1.3.4")
  implementation("androidx.camera:camera-camera2:1.3.4")
  implementation("androidx.camera:camera-lifecycle:1.3.4")
  implementation("androidx.camera:camera-view:1.3.4")
  implementation("com.microsoft.onnxruntime:onnxruntime-android:1.20.0")
  testImplementation("junit:junit:4.13.2")
}
