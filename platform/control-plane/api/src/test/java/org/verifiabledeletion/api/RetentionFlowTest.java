package org.verifiabledeletion.api;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.verifiabledeletion.api.request.DeletionRequestRepository;
import org.verifiabledeletion.api.request.DeletionService;
import org.verifiabledeletion.api.request.RetainedPieceRecord;
import org.verifiabledeletion.contracts.BusEnvelope;
import org.verifiabledeletion.contracts.RequestStatus;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.lineage.LineageEntry;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import java.time.Duration;
import java.time.temporal.ChronoUnit;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Retention switched on (it is off by default). Rule table for these tests:
 *   store s1          -> data type access-log -> keep 365 days after the request
 *   store s2, CHUNKs  -> data type legal      -> hold, no end date
 *   everything else   -> unclassified          -> delete now
 *
 * The default meaning of VERIFIED with retention on: every piece no rule keeps is proven gone,
 * and the kept pieces are listed with their rule and date. Kept pieces stay in the lineage
 * graph and are deleted by a follow-up request when their date comes.
 */
@SpringBootTest(properties = {
        "vd.bus.stores=s0,s1,s2",
        "vd.bus.max-attempts=3",
        "vd.bus.first-retry-after=1m",
        "vd.deletion.jobs-interval=1h",
        "vd.bus.relay-interval=1h",
        "vd.allow-dev-defaults=true",
        "vd.retention.enabled=true",
        "vd.retention.rules[0].data-type=access-log",
        "vd.retention.rules[0].keep-for=365d",
        "vd.retention.rules[0].source=placeholder: check DPDP Rules",
        "vd.retention.rules[1].data-type=legal",
        "vd.retention.rules[1].hold=true",
        "vd.retention.rules[1].source=court order (synthetic)",
        "vd.retention.data-types[s1]=access-log",
        "vd.retention.data-types[s2/CHUNK]=legal"
})
@Import({TestInfrastructure.class, ResultHandlingTest.Clocks.class})
class RetentionFlowTest {

    @Autowired
    DeletionService service;

    @Autowired
    DeletionRequestRepository repo;

    @Autowired
    LineageService lineage;

    @Autowired
    MutableClock clock;

    @Autowired
    JsonMapper json;

    private void upload(String subject, String doc, String... chunkStores) {
        lineage.recordUpload(new UploadRecord(subject,
                new Piece(PieceKind.DOCUMENT, "s0", "doc:" + doc, null, null),
                java.util.Arrays.stream(chunkStores)
                        .map(s -> new Piece(PieceKind.CHUNK, s, s + ":" + doc, null, null)).toList()));
    }

    private UUID submit(String subject) {
        return service.submit("""
                {"schemaVersion":"0.1","subjectId":"%s","idempotencyKey":"key-%s"}"""
                .formatted(subject, UUID.randomUUID())).request().id();
    }

    private void deleted(UUID id, String store, int attempt) {
        StoreHandlerResult r = new StoreHandlerResult(id, store, StoreHandlerResult.Outcome.DELETED, true,
                new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.CONTENT_HASH, true, List.of()), "test", null);
        service.onResult(json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                id + ":" + store + ":result:" + attempt, id, BusEnvelope.Type.STORE_RESULT, attempt, clock.instant(), r)));
    }

    private RequestStatus status(UUID id) {
        return repo.findById(id).orElseThrow().status();
    }

    private List<String> locators(String subject) {
        return lineage.reachable(subject).stream().map(LineageEntry::locator).toList();
    }

    @Test
    void retainedPiecesAreNotSentToStoresAndAreListedWhenTheRequestIsVerified() {
        upload("keep-a", "a1", "s0", "s1", "s2");
        UUID id = submit("keep-a");

        // Only s0 is told to delete: s1 is kept for a year, s2's chunk is on hold.
        assertThat(repo.tasks(id)).extracting(t -> t.store()).containsExactly("s0");
        List<RetainedPieceRecord> retained = repo.retained(id);
        assertThat(retained).extracting(RetainedPieceRecord::store, RetainedPieceRecord::decision, RetainedPieceRecord::dataType)
                .containsExactly(
                        org.assertj.core.groups.Tuple.tuple("s1", "ERASE_ON", "access-log"),
                        org.assertj.core.groups.Tuple.tuple("s2", "HOLD", "legal"));
        assertThat(retained.getFirst().eraseOn())
                .isEqualTo(repo.findById(id).orElseThrow().createdAt().plus(Duration.ofDays(365)).truncatedTo(ChronoUnit.MICROS));

        deleted(id, "s0", 1);

        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(repo.events(id).getLast().reason()).contains("2 piece(s) retained");
        // The kept pieces are still in the graph, so a later request can find them ...
        assertThat(locators("keep-a")).containsExactlyInAnyOrder("s1:a1", "s2:a1");
        // ... and the deletion is over, so the subject may upload again.
        upload("keep-a", "a2", "s0");
    }

    @Test
    void whenTheDateComesAFollowUpDeletesOnlyTheRetainedPiecesNotNewUploads() {
        upload("keep-b", "b1", "s0", "s1", "s2");
        UUID first = submit("keep-b");
        deleted(first, "s0", 1);
        assertThat(status(first)).isEqualTo(RequestStatus.VERIFIED);
        upload("keep-b", "b2", "s0"); // new data after the deletion: must survive the follow-up

        clock.advance(Duration.ofDays(364));
        assertThat(service.dueRetentionReleases()).doesNotContain(first);

        clock.advance(Duration.ofDays(2));
        assertThat(service.dueRetentionReleases()).contains(first);
        UUID followUp = service.releaseRetention(first).orElseThrow();

        assertThat(repo.findById(followUp).orElseThrow().reason()).isEqualTo("RETENTION_EXPIRED");
        assertThat(repo.retentionBasis(followUp)).isEqualTo(repo.retentionBasis(first));
        assertThat(repo.tasks(followUp)).singleElement().satisfies(t -> {
            assertThat(t.store()).isEqualTo("s1");
            // (check locators, not just "b2": a random request id can contain those two characters)
            assertThat(t.command()).contains("s1:b1").doesNotContain("doc:b2").doesNotContain("s0:b2");
        });
        // The hold is carried over to the follow-up, still with no end date.
        assertThat(repo.retained(followUp)).extracting(RetainedPieceRecord::store, RetainedPieceRecord::decision)
                .containsExactly(org.assertj.core.groups.Tuple.tuple("s2", "HOLD"));
        assertThat(repo.retained(first)).allMatch(p -> followUp.equals(p.supersededBy()));

        deleted(followUp, "s1", 1);

        assertThat(status(followUp)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(locators("keep-b")).containsExactlyInAnyOrder("s2:b1", "doc:b2", "s0:b2");
        assertThat(service.dueRetentionReleases()).doesNotContain(first, followUp);
        // Running the job again files nothing new (same idempotency key).
        assertThat(service.releaseRetention(first)).contains(followUp);
    }

    @Test
    void aReleaseBeforeTheRetentionDateDoesNotConsumeTheFollowUpKey() {
        String locator = "x".repeat(1024);
        lineage.recordUpload(new UploadRecord("early-release",
                Piece.of(PieceKind.DOCUMENT, "s1", locator, null), List.of()));
        UUID id = submit("early-release");
        assertThat(service.releaseRetention(id)).isEmpty();
        assertThat(repo.retained(id).getFirst().supersededBy()).isNull();
        clock.advance(Duration.ofDays(366));
        UUID released = service.releaseRetention(id).orElseThrow();
        assertThat(repo.tasks(released).getFirst().command()).contains(locator);
    }

    @Test
    void whenEveryPieceIsKeptTheRequestIsVerifiedAtOnceAndNothingIsSent() {
        lineage.recordUpload(new UploadRecord("keep-c",
                new Piece(PieceKind.DOCUMENT, "s1", "doc:c1", null, null), List.of()));
        UUID id = submit("keep-c");

        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(repo.tasks(id)).isEmpty();
        assertThat(repo.events(id).getLast().reason()).contains("nothing may be deleted yet");
        assertThat(locators("keep-c")).containsExactly("doc:c1");
    }
}
