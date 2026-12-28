// Rime Watch: the watch's end of the link to a Rime phone. docs/nixos/watch.md.
//
// The other end is nix/mobile/watch/rime-watch. Both test themselves against its vectors.json.
plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "com.rimeos.watch"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.rimeos.watch"
        // Wear OS 5, which the Galaxy Watch Ultra shipped with.
        minSdk = 34
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
        allWarningsAsErrors.set(true)
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.wear.compose.foundation)
    implementation(libs.androidx.wear.compose.material3)
    implementation(libs.androidx.health.services)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.core)

    testImplementation(libs.junit.jupiter)
    testRuntimeOnly(libs.junit.platform.launcher)
}

tasks.withType<Test>().configureEach {
    useJUnitPlatform()
    val vectors = rootProject.file("../nix/mobile/watch/rime-watch/vectors.json")
    inputs.file(vectors)
    systemProperty("rime.watch.vectors", vectors.path)
    val clock = rootProject.file("../nix/mobile/clock/rime-clock/vectors.json")
    inputs.file(clock)
    systemProperty("rime.clock.vectors", clock.path)
    testLogging {
        events("failed")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
