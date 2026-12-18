package org.verifiabledeletion.refapp;

import io.minio.MinioClient;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.verifiabledeletion.refapp.store.MinioObjectStore;

import java.nio.charset.StandardCharsets;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * The real MinIO client against a real MinIO server in Docker.
 *
 * minio/minio no longer exists on Docker Hub (deleted September 2026), so this uses the
 * community fork pgsty/silo, pinned to the same release RAGFlow's compose file uses.
 * Set MINIO_TEST_IMAGE to try another S3 server image instead.
 */
class MinioObjectStoreTest {

    static final String IMAGE = System.getenv().getOrDefault("MINIO_TEST_IMAGE", "pgsty/silo:RELEASE.2026-08-06T00-00-00Z");

    @Test
    void putThenReadBackThenExists() throws Exception {
        try (GenericContainer<?> minio = new GenericContainer<>(IMAGE)) {
            minio.withCommand("server", "/data")
                    .withExposedPorts(9000)
                    .waitingFor(Wait.forHttp("/minio/health/live").forPort(9000));
            minio.start();
            try (MinioClient client = MinioClient.builder()
                    .endpoint("http://" + minio.getHost() + ":" + minio.getMappedPort(9000))
                    .credentials("minioadmin", "minioadmin").build()) {
                MinioObjectStore store = new MinioObjectStore(client, "ref-uploads");

                assertThat(store.exists("documents/x")).isFalse();
                store.put("documents/x", "hello".getBytes(StandardCharsets.UTF_8), "text/plain");
                assertThat(store.exists("documents/x")).isTrue();
                assertThat(new String(store.get("documents/x"), StandardCharsets.UTF_8)).isEqualTo("hello");
            }
        }
    }
}
