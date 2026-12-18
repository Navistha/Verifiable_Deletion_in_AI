package org.verifiabledeletion.refapp.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;

/** Settings under "ref" in application.yml. */
@ConfigurationProperties("ref")
public record RefAppProperties(
        String controlPlaneUrl,
        String appKey,
        Minio minio,
        int chunkSize,
        int chunkOverlap,
        String embedder,
        Ollama ollama,
        Duration cacheTtl) {

    public record Minio(String endpoint, String accessKey, String secretKey, String bucket) {
    }

    public record Ollama(String url, String model) {
    }

    public RefAppProperties {
        if (chunkSize <= 0) {
            chunkSize = 800;
        }
        if (chunkOverlap < 0 || chunkOverlap >= chunkSize) {
            throw new IllegalArgumentException("ref.chunk-overlap must be >= 0 and smaller than ref.chunk-size");
        }
        if (cacheTtl == null) {
            cacheTtl = Duration.ofDays(1);
        }
    }
}
