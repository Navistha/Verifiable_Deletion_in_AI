package org.verifiabledeletion.lineage;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.jdbc.test.autoconfigure.AutoConfigureTestDatabase;
import org.springframework.boot.jdbc.test.autoconfigure.JdbcTest;
import org.springframework.jdbc.core.simple.JdbcClient;

import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * Runs against a real PostgreSQL in Docker (Testcontainers), with the real Flyway migration.
 * @JdbcTest rolls back every test's transaction, so each test starts from an empty graph.
 */
@JdbcTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
class LineageServiceTest {

    @Autowired
    LineageService lineage;

    @Autowired
    JdbcClient jdbc;

    private static UploadRecord uploadOfDoc7(String subject) {
        Piece doc = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/doc-7.pdf", "a".repeat(64));
        return new UploadRecord(subject, doc, List.of(
                Piece.of(PieceKind.CHUNK, "postgres", "chunks:7-0", "b".repeat(64)),
                Piece.of(PieceKind.EMBEDDING, "pgvector", "embeddings:7-0", null).derivedFrom("chunks:7-0"),
                Piece.of(PieceKind.CACHE_ENTRY, "redis", "answer:7-0", null).derivedFrom("chunks:7-0")));
    }

    @Test
    void planFindsEveryDerivedPieceGroupedByStore() {
        lineage.recordUpload(uploadOfDoc7("user-1"));

        DeletionPlan plan = lineage.plan("user-1");

        assertThat(plan.toDelete()).containsOnlyKeys("minio", "postgres", "pgvector", "redis");
        assertThat(plan.toDelete().get("pgvector")).singleElement()
                .extracting(LineageEntry::locator).isEqualTo("embeddings:7-0");
        assertThat(plan.keptShared()).isEmpty();
    }

    @Test
    void pieceOwnedByTwoSubjectsIsKept() {
        lineage.recordUpload(uploadOfDoc7("user-1"));
        lineage.recordUpload(uploadOfDoc7("user-2")); // same document, uploaded again by someone else

        DeletionPlan plan = lineage.plan("user-1");

        assertThat(plan.toDelete()).isEmpty();
        assertThat(plan.keptShared()).hasSize(4).allMatch(e -> e.ownerCount() == 2);
    }

    @Test
    void frozenSubjectCannotUploadMore() {
        lineage.recordUpload(uploadOfDoc7("user-1"));
        assertThat(lineage.freeze("user-1")).isTrue();

        assertThatThrownBy(() -> lineage.recordUpload(uploadOfDoc7("user-1")))
                .isInstanceOf(SubjectFrozenException.class);
    }

    @Test
    void cleanupRemovesExclusiveNodesKeepsSharedOnesAndLeavesATombstone() {
        lineage.recordUpload(uploadOfDoc7("user-1"));
        Piece otherDoc = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/doc-9.pdf", null);
        lineage.recordUpload(new UploadRecord("user-1", otherDoc, List.of()));
        lineage.recordUpload(new UploadRecord("user-2", otherDoc, List.of()));
        UUID requestId = UUID.randomUUID();

        lineage.cleanup("user-1", requestId);
        lineage.cleanup("user-1", requestId); // second call must do nothing

        assertThat(lineage.reachable("user-1")).isEmpty();
        assertThat(lineage.plan("user-2").toDelete().get("minio")).singleElement()
                .extracting(LineageEntry::locator).isEqualTo("uploads/doc-9.pdf");
        assertThat(jdbc.sql("select nodes_removed from lineage_tombstone where request_id = :r")
                .param("r", requestId).query(Integer.class).single()).isEqualTo(4);
        assertThat(jdbc.sql("select count(*) from lineage_tombstone").query(Integer.class).single()).isEqualTo(1);
    }

    @Test
    void partialCleanupKeepsRetainedPiecesReachableAndUnfreezesTheSubject() {
        lineage.recordUpload(uploadOfDoc7("user-4"));
        Piece shared = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/shared.pdf", null);
        lineage.recordUpload(new UploadRecord("user-4", shared, List.of()));
        lineage.recordUpload(new UploadRecord("user-5", shared, List.of()));
        lineage.freeze("user-4");
        // Keep only the cache entry (say a retention rule holds it); its parent chunk is removed.
        Set<Long> remove = lineage.plan("user-4").toDelete().values().stream().flatMap(List::stream)
                .filter(e -> e.kind() != PieceKind.CACHE_ENTRY).map(LineageEntry::nodeId).collect(Collectors.toSet());

        lineage.cleanup("user-4", UUID.randomUUID(), remove, true);

        // Still findable by a later request, through a direct edge from the subject.
        assertThat(lineage.reachable("user-4")).singleElement()
                .extracting(LineageEntry::locator).isEqualTo("answer:7-0");
        // user-4 no longer co-owns the shared document: user-5 alone can now delete it.
        assertThat(lineage.plan("user-5").toDelete().get("minio")).singleElement()
                .extracting(LineageEntry::locator).isEqualTo("uploads/shared.pdf");
        // The deletion is over, so new uploads are accepted again.
        lineage.recordUpload(new UploadRecord("user-4", Piece.of(PieceKind.DOCUMENT, "minio", "uploads/new.pdf", null), List.of()));
        assertThat(lineage.reachable("user-4")).hasSize(2);
    }

    @Test
    void childListedBeforeItsParentIsRejected() {
        Piece doc = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/doc-8.pdf", null);
        var bad = new UploadRecord("user-3", doc, List.of(
                Piece.of(PieceKind.EMBEDDING, "pgvector", "embeddings:8-0", null).derivedFrom("chunks:8-0")));
        assertThatThrownBy(() -> lineage.recordUpload(bad)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void selfReferenceIsRejectedBeforeItCanCreateAnUnreachableNode() {
        Piece doc = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/doc-9.pdf", null);
        Piece child = Piece.of(PieceKind.CHUNK, "postgres", "chunks:9", null);
        var bad = new UploadRecord("self-parent", doc, List.of(child.derivedFrom(child.locator())));
        assertThatThrownBy(() -> lineage.recordUpload(bad)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void duplicateLocatorsCannotSilentlyReplaceParents() {
        Piece doc = Piece.of(PieceKind.DOCUMENT, "minio", "uploads/doc-10.pdf", null);
        Piece child = Piece.of(PieceKind.CHUNK, "postgres", doc.locator(), null);
        var bad = new UploadRecord("duplicate-parent", doc, List.of(child));
        assertThatThrownBy(() -> lineage.recordUpload(bad)).isInstanceOf(IllegalArgumentException.class);
    }
}
