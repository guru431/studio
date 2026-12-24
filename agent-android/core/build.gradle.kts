import java.time.Duration

plugins {
    kotlin("jvm")
}

kotlin { jvmToolchain(17) }
sourceSets["test"].resources.srcDir("../../tests/android")
tasks.test { timeout.set(Duration.ofSeconds(60)) }

tasks.register<Sync>("fixture") {
    dependsOn("testClasses")
    from(sourceSets["test"].output)
    from(sourceSets["main"].output)
    from(configurations.testRuntimeClasspath)
    into(layout.buildDirectory.dir("fixture"))
}

dependencies {
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.10.2")
    implementation("com.lambdaworks:scrypt:1.4.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation("junit:junit:4.13.2")
}
