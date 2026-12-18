package org.verifiabledeletion.api;

import java.util.*;
import java.time.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.junit.jupiter.api.Test;
import org.verifiabledeletion.api.request.*;
import org.verifiabledeletion.contracts.*;
import org.verifiabledeletion.lineage.*;
import tools.jackson.databind.json.JsonMapper;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.jdbc.core.simple.JdbcClient;
import static org.assertj.core.api.Assertions.*;

@org.springframework.boot.test.context.SpringBootTest(properties = {
        "vd.bus.stores=s0,s1,s2", "vd.bus.max-attempts=3", "vd.bus.first-retry-after=1m",
        "vd.deletion.jobs-interval=1h", "vd.bus.relay-interval=1h", "vd.allow-dev-defaults=true"})
@org.springframework.context.annotation.Import({TestInfrastructure.class, ResultHandlingTest.Clocks.class})
class OverlapTest {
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
    @Autowired
    TransactionTemplate tx;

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
    void changedOwnershipCannotEraseAnUndispatchedLocator() {
        add("alice", "s0", "shared");
        add("bob", "s0", "shared");
        add("alice", "s1", "private");
        UUID a = submit("alice");
        assertThat(repo.tasks(a)).extracting(StoreTaskRecord::store).containsExactly("s1");
        assertThat(status(submit("bob"))).isEqualTo(RequestStatus.VERIFIED);
        assertThat(lineage.plan("alice").toDelete()).containsKey("s0");
        prove(a, "s1", 1, true);
        assertThat(lineage.reachable("alice")).extracting(LineageEntry::locator).contains("shared");
        assertThat(status(a)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(jdbc.sql("select count(*) from lineage_tombstone where request_id=:id").param("id", a).query(Integer.class).single()).isZero();
        service.close(a, "ownership changed");
        UUID retry = service.submit(body("alice").replace("request-alice", "replan-alice")).request().id();
        prove(retry, "s0", 1, true);
        prove(retry, "s1", 1, true);
        assertThat(status(retry)).isEqualTo(RequestStatus.VERIFIED);
    }

    @Test
    void staleProofMustNotOverrideANewerDirtyScan() {
        add("retryuser", "s0", "retry-doc");
        UUID a = submit("retryuser");
        clock.advance(Duration.ofMinutes(2));
        service.retryDue();
        assertThat(repo.task(a, "s0").orElseThrow().attempts()).isEqualTo(2);
        prove(a, "s0", 2, false);
        assertThat(status(a)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        service.retry(a);
        prove(a, "s0", 1, true);
        assertThat(status(a)).isNotEqualTo(RequestStatus.VERIFIED);
        prove(a, "s0", 2, true);
        assertThat(status(a)).isNotEqualTo(RequestStatus.VERIFIED);
        service.retryDue();
        prove(a, "s0", 3, true);
        assertThat(status(a)).isEqualTo(RequestStatus.VERIFIED);
    }

    @Test
    void exactDeadlineAlreadyExpires() {
        add("exact", "s0", "at-deadline");
        UUID a = submit("exact");
        clock.advance(Duration.between(clock.instant(), repo.findById(a).orElseThrow().deadline()));
        prove(a, "s0", 1, true);
        assertThat(status(a)).isEqualTo(RequestStatus.EXPIRED);
        assertThat(lineage.reachable("exact")).hasSize(1);
    }

    @Test
    void rollbackMustIncludeRequestEventsOutboxAndFreeze() {
        add("rollback", "s0", "rollback-doc");
        UUID rid = tx.execute((t)->{
            UUID id = submit("rollback");
            t.setRollbackOnly();
            return id;
        });
        assertThat(repo.findById(rid)).isEmpty();
        assertThat(repo.events(rid)).isEmpty();
        assertThat(jdbc.sql("select count(*) from outbox_message where payload like :id").param("id", "%" + rid + "%").query(Integer.class).single()).isZero();
        add("rollback", "s1", "rollback-doc2");
        assertThat(lineage.reachable("rollback")).hasSize(2);
    }

    @Test
    void sharedReceiptIsIdempotent() {
        add("once", "s0", "one-doc");
        UUID id = submit("once");
        prove(id, "s0", 1, true);
        assertThat(submit("once")).isEqualTo(id);
        assertThat(jdbc.sql("select count(*) from lineage_tombstone where request_id=:id").param("id", id).query(Integer.class).single()).isEqualTo(1);
    }

    @Test
    void additionalTargetInSameStoreAlsoNeedsFreshEvidence() {
        add("owner1", "s0", "shared-x");
        add("owner2", "s0", "shared-x");
        add("owner1", "s0", "solo-x");
        UUID a = submit("owner1");
        submit("owner2");
        prove(a, "s0", 1, true);
        assertThat(status(a)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(lineage.reachable("owner1")).hasSize(2);
    }
}
