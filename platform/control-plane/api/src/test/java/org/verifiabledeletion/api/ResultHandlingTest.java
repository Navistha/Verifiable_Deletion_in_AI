package org.verifiabledeletion.api;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.context.annotation.Primary;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.connection.CachingConnectionFactory;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.api.request.DeletionRequestRepository;
import org.verifiabledeletion.api.request.DeletionService;
import org.verifiabledeletion.api.request.IllegalActionException;
import org.verifiabledeletion.api.request.RejectedMessageException;
import org.verifiabledeletion.api.request.StoreTaskRecord;
import org.verifiabledeletion.bus.BusProperties;
import org.verifiabledeletion.bus.OutboxRelay;
import org.verifiabledeletion.completion.StoreTask;
import org.verifiabledeletion.contracts.BusEnvelope;
import org.verifiabledeletion.contracts.RequestStatus;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The result-handling rules, tested by calling DeletionService directly with a clock we move by hand.
 * No stub handlers and no waiting: the timers are set to 1 hour so they never fire during a test,
 * and the test calls retryDue() / expireOverdue() itself after moving the clock.
 *
 * (EndToEndTest covers the same code through HTTP and RabbitMQ; this class covers the corner
 * cases that are too timing-dependent to test there.)
 */
@SpringBootTest(properties = {
        "vd.bus.stores=s0,s1,s2,s3,s4,s5,s6,s7",
        "vd.bus.max-attempts=3",
        "vd.bus.first-retry-after=1m",
        "vd.deletion.jobs-interval=1h",
        "vd.bus.relay-interval=1h", // the outbox relay only runs when a test calls it
        "vd.allow-dev-defaults=true"
})
@Import({TestInfrastructure.class, ResultHandlingTest.Clocks.class})
class ResultHandlingTest {

    @TestConfiguration(proxyBeanMethods = false)
    static class Clocks {
        @Bean
        @Primary
        MutableClock testClock() {
            return new MutableClock(Instant.now());
        }
    }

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

    @Autowired
    JdbcClient jdbc;

    @Autowired
    OutboxRelay relay;

    @Autowired
    BusProperties busProps;

    @Autowired
    RabbitTemplate rabbit;

    // ------------------------------------------------------------------ helpers

    private UUID requestFor(String subject, String... stores) {
        List<Piece> derived = new ArrayList<>();
        for (String store : stores) {
            derived.add(new Piece(PieceKind.CHUNK, store, store + ":" + subject, null, null));
        }
        lineage.recordUpload(new UploadRecord(subject,
                new Piece(PieceKind.DOCUMENT, stores[0], "doc:" + subject, null, null), derived));
        String body = """
                {"schemaVersion":"0.1","subjectId":"%s","idempotencyKey":"key-%s"}""".formatted(subject, UUID.randomUUID());
        return service.submit(body).request().id();
    }

    private String result(UUID requestId, String store, StoreHandlerResult.Outcome outcome, int attempt, UUID messageId) {
        boolean failed = outcome == StoreHandlerResult.Outcome.FAILED;
        StoreHandlerResult r = new StoreHandlerResult(requestId, store, outcome, !failed,
                new StoreHandlerResult.Scan(failed ? StoreHandlerResult.ScanMethod.NONE : StoreHandlerResult.ScanMethod.CONTENT_HASH,
                        !failed, List.of()),
                failed ? null : "test:" + messageId, failed ? "boom" : null);
        return json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, messageId,
                requestId + ":" + store + ":result:" + attempt, requestId, BusEnvelope.Type.STORE_RESULT,
                attempt, clock.instant(), r));
    }

    private String result(UUID requestId, String store, StoreHandlerResult.Outcome outcome, int attempt) {
        return result(requestId, store, outcome, attempt, UUID.randomUUID());
    }

    private StoreTaskRecord task(UUID id, String store) {
        return repo.task(id, store).orElseThrow();
    }

    private RequestStatus status(UUID id) {
        return repo.findById(id).orElseThrow().status();
    }

    // ------------------------------------------------------------------ tests

    @Test
    void staleFailureIsIgnoredBudgetIsPerTaskAndAdminRetryCanStillFinishTheJob() {
        UUID id = requestFor("stale-subject", "s0");
        assertThat(task(id, "s0").attempts()).isEqualTo(1);

        // Nobody answers; after the backoff the scheduler (called by hand here) sends attempt 2.
        clock.advance(Duration.ofMinutes(2));
        service.retryDue();
        assertThat(task(id, "s0").attempts()).isEqualTo(2);

        // A FAILED answer to attempt 1 arrives late. It says nothing about attempt 2: ignored.
        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.FAILED, 1));
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.PENDING);
        assertThat(task(id, "s0").lastResult()).isNull();

        // FAILED for attempt 2 counts: still PENDING, retry scheduled, note explains.
        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.FAILED, 2));
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.PENDING);
        assertThat(task(id, "s0").note()).contains("failed on attempt 2");

        clock.advance(Duration.ofMinutes(5));
        service.retryDue();
        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.FAILED, 3));
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.GAVE_UP);
        assertThat(status(id)).isEqualTo(RequestStatus.PARTIALLY_DONE);

        // The operator fixes the store and retries: a fresh budget, sent on the next tick.
        assertThat(service.retry(id)).containsExactly("s0");
        assertThat(task(id, "s0").maxAttempts()).isEqualTo(6);
        service.retryDue();
        assertThat(task(id, "s0").attempts()).isEqualTo(4);
        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.DELETED, 4));

        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(lineage.reachable("stale-subject")).isEmpty();
        assertThatThrownBy(() -> service.retry(id)).isInstanceOf(IllegalActionException.class);
    }

    @Test
    void manyResultsAtTheSameMomentVerifyTheRequestExactlyOnce() throws Exception {
        String[] stores = {"s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7"};
        UUID id = requestFor("busy-subject", stores);

        // All eight answers are released at the same instant on eight threads. Without the request
        // row lock, two of them could each see "7 of 8 done" and the request would never complete.
        ExecutorService pool = Executors.newFixedThreadPool(stores.length);
        CountDownLatch go = new CountDownLatch(1);
        List<Future<?>> done = new ArrayList<>();
        for (String store : stores) {
            String message = result(id, store, StoreHandlerResult.Outcome.DELETED, 1);
            done.add(pool.submit(() -> {
                go.await();
                service.onStoreResult(message);
                return null;
            }));
        }
        go.countDown();
        for (Future<?> f : done) {
            f.get();
        }
        pool.shutdown();

        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(repo.events(id)).extracting(e -> e.toStatus().name())
                .containsExactly("RECEIVED", "FANNED_OUT", "VERIFIED");
        assertThat(jdbc.sql("select count(*) from lineage_tombstone where request_id = :id")
                .param("id", id).query(Integer.class).single()).isEqualTo(1);
    }

    @Test
    void theSameMessageDeliveredTwiceIsHandledOnce() {
        UUID id = requestFor("dup-subject", "s0", "s1");
        UUID messageId = UUID.randomUUID();
        String failed = result(id, "s0", StoreHandlerResult.Outcome.FAILED, 1, messageId);

        service.onStoreResult(failed);
        String noteAfterFirst = task(id, "s0").note();
        clock.advance(Duration.ofSeconds(1));
        service.onStoreResult(failed); // RabbitMQ redelivered it

        assertThat(task(id, "s0").note()).isEqualTo(noteAfterFirst);
        assertThat(jdbc.sql("select count(*) from processed_message where message_id = :m")
                .param("m", messageId).query(Integer.class).single()).isEqualTo(1);
    }

    @Test
    void resultFromAStoreThatWasNeverAskedIsRejected() {
        UUID id = requestFor("wrong-store-subject", "s0");

        assertThatThrownBy(() -> service.onStoreResult(result(id, "s5", StoreHandlerResult.Outcome.DELETED, 1)))
                .isInstanceOf(RejectedMessageException.class)
                .hasMessageContaining("never asked");
        assertThatThrownBy(() -> service.onStoreResult(result(UUID.randomUUID(), "s0", StoreHandlerResult.Outcome.DELETED, 1)))
                .isInstanceOf(RejectedMessageException.class)
                .hasMessageContaining("unknown request");
    }

    @Test
    void overdueRequestExpiresAndLateResultsChangeNothing() {
        UUID id = requestFor("slow-subject", "s0");

        clock.advance(Duration.ofDays(31)); // default deadline is 30 days
        service.expireOverdue();
        assertThat(status(id)).isEqualTo(RequestStatus.EXPIRED);

        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.DELETED, 1));
        assertThat(status(id)).isEqualTo(RequestStatus.EXPIRED);
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.PENDING);
    }

    @Test
    void brokerDownBetweenSavingAndPublishingLosesNothing() {
        // The request and its command are saved together (one transaction) ...
        UUID id = requestFor("outbox-subject", "s7");
        int pending = jdbc.sql("select count(*) from outbox_message where published_at is null and payload like :id")
                .param("id", "%" + id + "%").query(Integer.class).single();
        assertThat(pending).as("command + status events waiting in the outbox").isGreaterThanOrEqualTo(2);

        // ... then publishing fails: here a relay whose broker cannot be reached (port 1).
        CachingConnectionFactory deadBroker = new CachingConnectionFactory("localhost", 1);
        deadBroker.setPublisherConfirmType(CachingConnectionFactory.ConfirmType.SIMPLE);
        OutboxRelay brokenRelay = new OutboxRelay(jdbc, new RabbitTemplate(deadBroker), busProps);
        assertThatThrownBy(brokenRelay::publishPending).isInstanceOf(RuntimeException.class);
        deadBroker.destroy();
        assertThat(jdbc.sql("select count(*) from outbox_message where published_at is null and payload like :id")
                .param("id", "%" + id + "%").query(Integer.class).single())
                .as("nothing marked published when the broker did not confirm").isEqualTo(pending);

        // The broker is back (the real relay): everything goes out, and the command reaches the store queue.
        while (relay.publishPending() > 0) {
            // drain the whole outbox, other tests' rows included
        }
        assertThat(jdbc.sql("select count(*) from outbox_message where published_at is null and payload like :id")
                .param("id", "%" + id + "%").query(Integer.class).single()).isZero();
        boolean found = false;
        for (Message m = rabbit.receive(BusProperties.storeQueue("s7"), 2000); m != null && !found;
             m = rabbit.receive(BusProperties.storeQueue("s7"), 500)) {
            found = new String(m.getBody(), java.nio.charset.StandardCharsets.UTF_8).contains(id.toString());
        }
        assertThat(found).as("command for the request arrived on vd.store.s7").isTrue();
    }

    @Test
    void lateProofCannotWinAgainstASlowExpiryJob() {
        UUID id = requestFor("deadline-before-job", "s0");
        clock.advance(Duration.ofDays(31));
        service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.DELETED, 1));
        assertThat(status(id)).isEqualTo(RequestStatus.EXPIRED);
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.PENDING);
    }

    @Test
    void proofForAnUnsentAttemptIsRejected() {
        UUID id = requestFor("future-attempt", "s0");
        assertThatThrownBy(() -> service.onStoreResult(result(id, "s0", StoreHandlerResult.Outcome.DELETED, 2)))
                .isInstanceOf(RejectedMessageException.class);
        assertThat(task(id, "s0").state()).isEqualTo(StoreTask.State.PENDING);
    }
}
