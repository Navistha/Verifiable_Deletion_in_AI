package org.verifiabledeletion.api;

import java.util.*;
import java.time.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.junit.jupiter.api.Test;
import org.verifiabledeletion.api.request.*;
import org.verifiabledeletion.contracts.*;
import org.verifiabledeletion.lineage.*;
import org.verifiabledeletion.completion.*;
import tools.jackson.databind.json.JsonMapper;
import org.springframework.jdbc.core.simple.JdbcClient;
import static org.assertj.core.api.Assertions.*;

@org.springframework.boot.test.context.SpringBootTest(properties = {
        "vd.bus.stores=s0,s1,s2", "vd.bus.max-attempts=3", "vd.bus.first-retry-after=1m",
        "vd.deletion.jobs-interval=1h", "vd.bus.relay-interval=1h", "vd.allow-dev-defaults=true"})
@org.springframework.context.annotation.Import({TestInfrastructure.class, ResultHandlingTest.Clocks.class})
class DeletionBoundaryTest {
    @Autowired
    LineageService lineage;
    @Autowired
    DeletionService service;
    @Autowired
    DeletionRequestRepository repo;
    @Autowired
    JsonMapper json;
    @Autowired
    MutableClock clock;
    @Autowired
    JdbcClient jdbc;

    void add(String user, String store, String locator) {
        lineage.recordUpload(new UploadRecord(user, Piece.of(PieceKind.DOCUMENT, store, locator, null), List.of()));
    }

    String body(String user) {
        return json.writeValueAsString(Map.of("schemaVersion", "0.1", "subjectId", user, "idempotencyKey", "request-" + user));
    }

    UUID submit(String user) {
        return service.submit(body(user)).request().id();
    }

    void prove(UUID rid, String store, int attempt, boolean clean) {
        var result = new StoreHandlerResult(rid, store, StoreHandlerResult.Outcome.DELETED, true,
                new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.LOCATOR, clean, clean ? List.of() : List.of("still-there")), "scan:test", null);
        service.onStoreResult(json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(), 
                rid + ":proof", rid, BusEnvelope.Type.STORE_RESULT, attempt, clock.instant(), result)));
    }

    RequestStatus status(UUID rid) {
        return repo.findById(rid).orElseThrow().status();
    }


    @Test
    void sharedReportCannotVerifyAnExclusiveTarget() {
        add("private-owner", "s0", "private-doc");
        UUID id = submit("private-owner");
        var scan = new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.NONE, false, List.of());
        var result = new StoreHandlerResult(id, "s0", StoreHandlerResult.Outcome.RETAINED_SHARED,
                false, scan, "test:retained", null);
        service.onStoreResult(json.writeValueAsString(BusEnvelope.first(id + ":result", id,
                BusEnvelope.Type.STORE_RESULT, result, clock.instant())));
        assertThat(status(id)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(lineage.reachable("private-owner")).hasSize(1);
    }

    @Test
    void cannotAddOwnerAfterPhysicalDeletionWasQueued() {
        add("original", "s0", "busy-doc");
        UUID id = submit("original");
        assertThat(repo.tasks(id)).hasSize(1);
        assertThatThrownBy(() -> add("incoming", "s0", "busy-doc"))
                .isInstanceOf(UploadInProgressException.class);
        assertThat(lineage.reachable("incoming")).isEmpty();
    }

    @Test
    void conflictingHashMustNotReuseTheOriginalFingerprint() {
        var a = Piece.of(PieceKind.DOCUMENT, "s0", "stable-name", "a".repeat(64));
        var b = Piece.of(PieceKind.DOCUMENT, "s0", "stable-name", "b".repeat(64));
        lineage.recordUpload(new UploadRecord("hash-user", a, List.of()));
        assertThatThrownBy(() -> lineage.recordUpload(new UploadRecord("hash-user", b, List.of())))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void samePieceMayGainItsFirstKnownFingerprint() {
        add("late-hash", "s0", "no-hash");
        var doc = Piece.of(PieceKind.DOCUMENT, "s0", "no-hash", "c".repeat(64));
        lineage.recordUpload(new UploadRecord("late-hash", doc, List.of()));
        assertThat(lineage.reachable("late-hash").getFirst().contentHash()).isEqualTo("c".repeat(64));
    }

    @Test
    void maxContractLocatorFitsTheGraphAndCommand() {
        String locator = "x".repeat(1024);
        add("long-locator", "s0", locator);
        var id = submit("long-locator");
        assertThat(repo.tasks(id).getFirst().command()).contains(locator);
    }

    @Test
    void longestModelIdFitsThePrefixedTaskKey() {
        String model = "m".repeat(63);
        var doc = Piece.of(PieceKind.DOCUMENT, "s0", "model-doc", null);
        var shard = Piece.of(PieceKind.MODEL_SHARD, model, "training-id", null);
        lineage.recordUpload(new UploadRecord("long-model", doc, List.of(shard)));
        var id = submit("long-model");
        assertThat(repo.task(id, "model:" + model)).isPresent();
    }

    @Test
    void repeatReleaseCannotStartAnEmptyDeletion() {
        UUID id = submit("nothing-held");
        assertThat(service.releaseRetention(id)).isEmpty();
        assertThat(lineage.reachable("nothing-held")).isEmpty();
    }

    @Test
    void overlongHandlerDetailMustNotBreakStatusEvents() {
        add("verbose", "s0", "verbose-doc");
        UUID id = submit("verbose");
        var scan = new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.LOCATOR, false,
                List.of("path".repeat(1200)));
        var result = new StoreHandlerResult(id, "s0", StoreHandlerResult.Outcome.DELETED,
                true, scan, "test:dirty", null);
        service.onStoreResult(json.writeValueAsString(BusEnvelope.first(id + ":result", id,
                BusEnvelope.Type.STORE_RESULT, result, clock.instant())));
        assertThat(status(id)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(jdbc.sql("select max(length(reason)) from request_event where request_id=:id")
                .param("id", id).query(Integer.class).single()).isLessThanOrEqualTo(4000);
    }

    @Test
    void retryCannotReopenAnOverduePartialRequest() {
        add("late-retry", "s0", "bad-doc");
        UUID id = submit("late-retry");
        prove(id, "s0", 1, false);
        clock.advance(Duration.ofDays(31));
        assertThatThrownBy(() -> service.retry(id)).isInstanceOf(IllegalActionException.class);
        assertThat(repo.tasks(id).getFirst().state()).isEqualTo(StoreTask.State.REPORTED);
    }

    @Test
    void duplicateKeyWithDifferentIntentIsRejected() {
        submit("same-key");
        var changed = json.writeValueAsString(Map.of("schemaVersion", "0.1", "subjectId", "same-key",
                "idempotencyKey", "request-same-key", "reason", "ACCOUNT_CLOSED"));
        assertThatThrownBy(() -> service.submit(changed)).isInstanceOf(InvalidRequestException.class);
    }


}
