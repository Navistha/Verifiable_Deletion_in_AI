package org.verifiabledeletion.refapp;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Primary;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.verifiabledeletion.refapp.embed.HashingEmbedder;
import org.verifiabledeletion.refapp.ingest.UploadService;
import org.verifiabledeletion.refapp.lineage.LineageClient;
import org.verifiabledeletion.refapp.lineage.LineageUpload;
import org.verifiabledeletion.refapp.lineage.LineageUnavailableException;
import org.verifiabledeletion.refapp.lineage.SubjectBeingDeletedException;
import org.verifiabledeletion.refapp.store.CacheStore;
import org.verifiabledeletion.refapp.store.DocumentRepository;
import org.verifiabledeletion.refapp.store.ObjectStore;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The whole upload path against real PostgreSQL (pgvector) and Redis in Docker (files in memory).
 * The control plane is replaced by a fake LineageClient that also checks, at the moment it is
 * called, that nothing has been written yet (write-ahead lineage).
 */
@SpringBootTest(properties = {"ref.embedder=hashing", "ref.chunk-size=120", "ref.chunk-overlap=20",
        "ref.minio.endpoint=http://localhost:1"}) // never called: files go to InMemoryObjectStore
@Testcontainers
class UploadFlowTest {

    @Container
    @ServiceConnection
    static PostgreSQLContainer postgres = new PostgreSQLContainer("pgvector/pgvector:pg16");

    @Container
    @ServiceConnection(name = "redis")
    static final GenericContainer<?> redis = new GenericContainer<>("redis:7");

    static {
        redis.withExposedPorts(6379);
    }

    /** Stands in for the control plane. */
    static class FakeLineage implements LineageClient {
        final List<LineageUpload> recorded = new CopyOnWriteArrayList<>();
        final Set<String> beingDeleted = ConcurrentHashMap.newKeySet();
        volatile boolean down;
        volatile ObjectStore objects;
        volatile boolean wroteBeforeLineage;

        @Override
        public void record(LineageUpload upload) {
            if (down) {
                throw new LineageUnavailableException("down", null);
            }
            if (beingDeleted.contains(upload.subjectId())) {
                throw new SubjectBeingDeletedException(upload.subjectId());
            }
            String key = upload.document().locator().substring(upload.document().locator().indexOf('/') + 1);
            if (objects != null && objects.exists(key)) {
                wroteBeforeLineage = true;
            }
            recorded.add(upload);
        }
    }

    @TestConfiguration(proxyBeanMethods = false)
    static class Fakes {
        @Bean
        @Primary
        FakeLineage fakeLineage() {
            return new FakeLineage();
        }

        /** Files in memory keep this test fast; MinioObjectStoreTest covers the real MinIO client. */
        @Bean
        @Primary
        InMemoryObjectStore inMemoryObjects() {
            return new InMemoryObjectStore();
        }
    }

    @Autowired
    UploadService uploads;

    @Autowired
    FakeLineage lineage;

    @Autowired
    ObjectStore objects;

    @Autowired
    DocumentRepository documents;

    @Autowired
    CacheStore cache;

    private static final String TEXT = """
            RabbitMQ moves a message that keeps failing to a dead letter queue instead of dropping it.
            The outbox pattern saves the message in the same database transaction as the change it describes.
            Pasta needs salted water, and basil goes in at the very end so it keeps its smell.
            """;

    private static byte[] bytes(String s) {
        return s.getBytes(StandardCharsets.UTF_8);
    }

    @Autowired
    InMemoryObjectStore memoryObjects;

    @BeforeEach
    void wire() {
        lineage.objects = objects;
        lineage.down = false;
        memoryObjects.down = false;
    }

    @Test
    void storeDownAfterLineageIsA503AndTheLineageStillCoversThePlannedPieces() {
        memoryObjects.down = true;

        assertThatThrownBy(() -> uploads.upload("gus", "x.txt", bytes(TEXT)))
                .isInstanceOf(org.verifiabledeletion.refapp.ingest.StorageUnavailableException.class);
        // The safe mistake: lineage lists pieces that were never written; nothing exists that it misses.
        assertThat(lineage.recorded.getLast().subjectId()).isEqualTo("gus");
        assertThat(documents.documentsOf("gus")).isEmpty();
    }

    @Test
    void uploadRecordsLineageFirstThenEveryPieceExistsWhereLineageSays() {
        UploadService.Uploaded up = uploads.upload("alice", "notes.txt", bytes(TEXT));

        assertThat(lineage.wroteBeforeLineage).isFalse();
        LineageUpload sent = lineage.recorded.getLast();
        assertThat(sent.subjectId()).isEqualTo("alice");
        assertThat(up.chunks()).isGreaterThan(1);
        // document + document row + (chunk + embedding) per chunk + preview
        assertThat(sent.derived()).hasSize(1 + 2 * up.chunks() + 1);

        // Every locator we reported points at something that really exists.
        String docKey = "documents/" + up.documentId();
        assertThat(sent.document().locator()).isEqualTo("ref-uploads/" + docKey);
        assertThat(objects.exists(docKey)).isTrue();
        for (LineageUpload.Piece p : sent.derived()) {
            switch (p.kind()) {
                case "ROW" -> assertThat(documents.count("ref_document", "id", idOf(p))).isEqualTo(1);
                case "CHUNK" -> assertThat(documents.count("ref_chunk", "id", idOf(p))).isEqualTo(1);
                case "EMBEDDING" -> {
                    assertThat(documents.count("ref_embedding", "id", idOf(p))).isEqualTo(1);
                    assertThat(p.derivedFrom()).startsWith("refapp.ref_chunk/");
                }
                case "CACHE_ENTRY" -> assertThat(cache.preview(up.documentId().toString())).startsWith("RabbitMQ");
                default -> throw new AssertionError(p.kind());
            }
        }
    }

    @Test
    void searchFindsTheRightChunkAndOnlyInTheUsersOwnFiles() {
        uploads.upload("bob", "bob.txt", bytes(TEXT));
        uploads.upload("carol", "carol.txt", bytes("dead letter queue dead letter queue rabbitmq"));

        List<DocumentRepository.Hit> hits = documents.search("bob",
                new HashingEmbedder().embed(List.of("dead letter queue rabbitmq")).getFirst(), 3);

        assertThat(hits).isNotEmpty();
        assertThat(hits.getFirst().text()).contains("dead letter");
        assertThat(hits).allSatisfy(h -> assertThat(h.filename()).isEqualTo("bob.txt"));
    }

    @Test
    void userBeingDeletedCannotUploadAndNothingIsStored() {
        lineage.beingDeleted.add("dave");

        assertThatThrownBy(() -> uploads.upload("dave", "x.txt", bytes(TEXT)))
                .isInstanceOf(SubjectBeingDeletedException.class);
        assertThat(documents.documentsOf("dave")).isEmpty();
    }

    @Test
    void lineageDownMeansNoUpload() {
        lineage.down = true;

        assertThatThrownBy(() -> uploads.upload("erin", "x.txt", bytes(TEXT)))
                .isInstanceOf(LineageUnavailableException.class);
        assertThat(documents.documentsOf("erin")).isEmpty();
    }

    @Test
    void binaryOrEmptyFilesAreRefusedBeforeAnythingHappens() {
        int before = lineage.recorded.size();
        assertThatThrownBy(() -> uploads.upload("fay", "x.bin", new byte[]{0, 1, 2, (byte) 0xff}))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> uploads.upload("fay", "x.txt", bytes("   ")))
                .isInstanceOf(IllegalArgumentException.class);
        assertThat(lineage.recorded).hasSize(before);
    }

    private static UUID idOf(LineageUpload.Piece p) {
        return UUID.fromString(p.locator().substring(p.locator().indexOf('/') + 1));
    }
}
