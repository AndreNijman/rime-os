// Rime Watch: the watch's end of the link to a Rime phone. docs/nixos/watch.md.
//
// The other end is nix/mobile/watch/rime-watch. Both test themselves against its vectors.json.
import javax.inject.Inject
import org.gradle.process.ExecOperations
import java.io.ByteArrayOutputStream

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

/**
 * The watch faces in faces/, each built as the separate, code-free package Watch Face Push wants, signed with a key
 * that is not the app's (Wear OS refuses a face signed like the app that pushes it), and passed by Google's own
 * checker, whose token the watch asks for. The key stays in ~/.android: with a new one the watch takes the old face
 * off and adds the new, and the wearer has to choose it again.
 *
 * With [pushed] off, the same faces as packages to install by themselves with adb: no app, no token.
 */
abstract class BuildFaces : DefaultTask() {
    @get:InputDirectory @get:PathSensitive(PathSensitivity.RELATIVE) abstract val faces: DirectoryProperty
    @get:Classpath abstract val validator: ConfigurableFileCollection
    @get:Input abstract val app: Property<String>
    @get:Input abstract val pushed: Property<Boolean>
    @get:Input abstract val version: Property<Int>
    @get:Input abstract val tools: Property<String>
    @get:Internal abstract val sdk: DirectoryProperty
    @get:Internal abstract val key: RegularFileProperty
    @get:OutputDirectory abstract val out: DirectoryProperty
    @get:Inject abstract val exec: ExecOperations

    private fun run(vararg command: Any): String {
        val said = ByteArrayOutputStream()
        val r = exec.exec {
            commandLine(command.map { it.toString() })
            standardOutput = said
            errorOutput = said
            isIgnoreExitValue = true
        }
        if (r.exitValue != 0) throw GradleException("${command.first()} failed:\n$said")
        return said.toString()
    }

    @TaskAction
    fun build() {
        val bin = sdk.get().dir("build-tools/${tools.get()}").asFile
        val java = File(System.getProperty("java.home"), "bin")
        val from = faces.get().asFile
        val store = key.get().asFile
        if (!store.exists()) {
            store.parentFile.mkdirs()
            run(File(java, "keytool"), "-genkeypair", "-keystore", store, "-storepass", "android", "-alias", "faces",
                "-keyalg", "RSA", "-keysize", "2048", "-validity", "10950", "-dname", "CN=Rime watch faces")
        }
        val to = out.get().dir("faces").asFile
        to.deleteRecursively()
        to.mkdirs()
        for (face in from.listFiles()!!.filter { File(it, "res/raw/watchface.xml").exists() }.sorted()) {
            val work = File(temporaryDir, face.name).apply { deleteRecursively(); mkdirs() }
            run(File(bin, "aapt2"), "compile", "--dir", File(from, "common/res"), "-o", File(work, "common.zip"))
            run(File(bin, "aapt2"), "compile", "--dir", File(face, "res"), "-o", File(work, "face.zip"))
            val name = "${app.get()}.${if (pushed.get()) "watchfacepush" else "face"}.${face.name}"
            run(File(bin, "aapt2"), "link", "-I", sdk.get().file("platforms/android-36/android.jar"),
                "--manifest", File(from, "AndroidManifest.xml"),
                // Both: the watch looks its files up under the package's name, and finds none if only the first is renamed.
                "--rename-manifest-package", name, "--rename-resources-package", name,
                "--version-code", version.get(), "--version-name", version.get(),
                "-o", File(work, "linked.apk"), File(work, "common.zip"), File(work, "face.zip"))
            val inside = run(File(bin, "aapt2"), "dump", "resources", File(work, "linked.apk"))
            if ("Package name=$name " !in inside) throw GradleException("the watch would find nothing in $name:\n$inside")
            val apk = File(to, "${face.name}.apk")
            run(File(bin, "zipalign"), "-f", "4", File(work, "linked.apk"), apk)
            run(File(bin, "apksigner"), "sign", "--v4-signing-enabled", "false", "--ks", store, "--ks-pass", "pass:android", apk)
            if (!pushed.get()) continue
            val verdict = run(File(java, "java"), "-jar", validator.singleFile, "--apk_path=$apk", "--package_name=${app.get()}")
            val token = Regex("generated token: (\\S+)").find(verdict)?.groupValues?.get(1)
                ?: throw GradleException("the ${face.name} face did not pass:\n$verdict")
            File(to, "${face.name}.token").writeText(token)
        }
    }
}

val faceValidator: Configuration by configurations.creating

fun BuildFaces.common() {
    faces.set(layout.projectDirectory.dir("faces"))
    validator.from(faceValidator)
    app.set(android.defaultConfig.applicationId)
    version.set(android.defaultConfig.versionCode)
    tools.set(android.buildToolsVersion)
    key.set(File(System.getProperty("user.home"), ".android/rime-faces.keystore"))
}

androidComponents {
    onVariants { variant ->
        val task = tasks.register<BuildFaces>("build${variant.name.replaceFirstChar(Char::uppercase)}Faces") {
            common()
            sdk.set(sdkComponents.sdkDirectory)
            pushed.set(true)
        }
        variant.sources.assets?.addGeneratedSourceDirectory(task, BuildFaces::out)
    }
    tasks.register<BuildFaces>("standaloneFaces") {
        description = "The watch faces as packages to install with adb, without the Rime app, in build/standalone/faces."
        group = "build"
        common()
        sdk.set(sdkComponents.sdkDirectory)
        pushed.set(false)
        out.set(layout.buildDirectory.dir("standalone"))
    }
}

dependencies {
    faceValidator(libs.watchface.validator)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.wear.compose.foundation)
    implementation(libs.androidx.wear.compose.material3)
    implementation(libs.androidx.health.services)
    implementation(libs.androidx.watchfacepush)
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
