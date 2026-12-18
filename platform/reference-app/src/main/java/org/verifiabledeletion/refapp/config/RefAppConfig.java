package org.verifiabledeletion.refapp.config;

import io.minio.MinioClient;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.web.client.RestClient;
import org.verifiabledeletion.refapp.embed.Embedder;
import org.verifiabledeletion.refapp.embed.HashingEmbedder;
import org.verifiabledeletion.refapp.embed.OllamaEmbedder;
import org.verifiabledeletion.refapp.ingest.Chunker;
import org.verifiabledeletion.refapp.lineage.HttpLineageClient;
import org.verifiabledeletion.refapp.lineage.LineageClient;
import org.verifiabledeletion.refapp.store.CacheStore;
import org.verifiabledeletion.refapp.store.MinioObjectStore;
import org.verifiabledeletion.refapp.store.ObjectStore;

import java.time.Clock;

/** Builds the app's parts from the settings in application.yml. */
@Configuration(proxyBeanMethods = false)
public class RefAppConfig {

    @Bean
    Clock clock() {
        return Clock.systemUTC();
    }

    @Bean
    Chunker chunker(RefAppProperties props) {
        return new Chunker(props.chunkSize(), props.chunkOverlap());
    }

    @Bean
    Embedder embedder(RefAppProperties props, RestClient.Builder http) {
        return switch (props.embedder()) {
            case "ollama" -> new OllamaEmbedder(http.clone(), props.ollama().url(), props.ollama().model());
            case "hashing" -> new HashingEmbedder();
            default -> throw new IllegalArgumentException("ref.embedder must be 'ollama' or 'hashing', not " + props.embedder());
        };
    }

    @Bean
    LineageClient lineageClient(RefAppProperties props, RestClient.Builder http) {
        return new HttpLineageClient(http.clone(), props.controlPlaneUrl(), props.appKey());
    }

    @Bean
    MinioClient minioClient(RefAppProperties props) {
        return MinioClient.builder()
                .endpoint(props.minio().endpoint())
                .credentials(props.minio().accessKey(), props.minio().secretKey())
                .build();
    }

    @Bean
    ObjectStore objectStore(MinioClient minio, RefAppProperties props) {
        return new MinioObjectStore(minio, props.minio().bucket());
    }

    @Bean
    CacheStore cacheStore(StringRedisTemplate redis, RefAppProperties props) {
        return new CacheStore(redis, props.cacheTtl());
    }
}
