package org.verifiabledeletion.api;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.api.request.DeletionRequestRepository;
import org.verifiabledeletion.api.request.DeletionService;
import org.verifiabledeletion.api.request.RejectedMessageException;
import org.verifiabledeletion.api.request.StoreTaskRecord;
import org.verifiabledeletion.bus.BusProperties;
import org.verifiabledeletion.completion.ModelBranch;
import org.verifiabledeletion.completion.StoreTask;
import org.verifiabledeletion.contracts.BusEnvelope;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.contracts.RequestStatus;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.UnlearnResult;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import java.time.Duration;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * The unlearning branch (contract 7, a PROPOSAL until ml3 signs it): a subject whose data was
 * used to train a model has MODEL_SHARD pieces in the lineage graph. Deleting rows cannot remove
 * those, so the control plane asks the ML worker to unlearn, and under the default STRICT policy
 * the request is VERIFIED only if the worker reports passing forgetting checks.
 *
 * Same settings and clock as ResultHandlingTest, so Spring reuses that test's application context.
 */
@SpringBootTest(properties = {
        "vd.bus.stores=s0,s1,s2,s3,s4,s5,s6,s7",
        "vd.bus.max-attempts=3",
        "vd.bus.first-retry-after=1m",
        "vd.deletion.jobs-interval=1h",
        "vd.bus.relay-interval=1h",
        "vd.allow-dev-defaults=true"
})
@Import({TestInfrastructure.class, ResultHandlingTest.Clocks.class})
class UnlearningFlowTest {

    private static final String MODEL = "model-tier1";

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
    ContractValidator validator;

    /** One document in store s0, one chunk in s0, and the document was used to train MODEL. */
    private UUID requestWithModel(String subject) {
        lineage.recordUpload(new UploadRecord(subject,
                new Piece(PieceKind.DOCUMENT, "s0", "doc:" + subject, null, null),
                List.of(new Piece(PieceKind.CHUNK, "s0", "chunk:" + subject, null, null),
                        new Piece(PieceKind.MODEL_SHARD, MODEL, "train-set-3:" + subject, null, null))));
        return service.submit("""
                {"schemaVersion":"0.1","subjectId":"%s","idempotencyKey":"key-%s"}"""
                .formatted(subject, UUID.randomUUID())).request().id();
    }

    private String storeDeleted(UUID id, String store) {
        StoreHandlerResult r = new StoreHandlerResult(id, store, StoreHandlerResult.Outcome.DELETED, true,
                new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.CONTENT_HASH, true, List.of()), "test", null);
        return json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                id + ":" + store + ":result:1", id, BusEnvelope.Type.STORE_RESULT, 1, clock.instant(), r));
    }

    private String unlearned(UUID id, String model, UnlearnResult.Outcome outcome, int attempt, boolean checkPasses) {
        UnlearnResult r = new UnlearnResult(id, model, outcome,
                outcome == UnlearnResult.Outcome.FAILED ? null : "SISA_RETRAIN", false,
                outcome == UnlearnResult.Outcome.FAILED ? List.of()
                        : List.of(new UnlearnResult.Check("membership-inference", checkPasses, 0.5, 0.55)),
                new UnlearnResult.Cost(12.0, 0.0),
                outcome == UnlearnResult.Outcome.FAILED ? null : "ml3:run-1",
                outcome == UnlearnResult.Outcome.FAILED ? "out of GPU memory" : null);
        return json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                id + ":model:" + model + ":result:" + attempt, id, BusEnvelope.Type.UNLEARN_RESULT, attempt,
                clock.instant(), r));
    }

    private StoreTaskRecord modelTask(UUID id) {
        return repo.task(id, DeletionService.MODEL_PREFIX + MODEL).orElseThrow();
    }

    private RequestStatus status(UUID id) {
        return repo.findById(id).orElseThrow().status();
    }

    private ModelBranch branch(UUID id) {
        return repo.findById(id).orElseThrow().modelBranch();
    }

    @Test
    void modelShardBecomesAnUnlearnRequestThatMatchesContract7() {
        UUID id = requestWithModel("ml-plan");

        assertThat(modelTask(id).state()).isEqualTo(StoreTask.State.PENDING);
        assertThat(branch(id)).isEqualTo(ModelBranch.PENDING);
        // The store command must not contain the model shard: a store handler cannot delete it.
        assertThat(repo.task(id, "s0").orElseThrow().command()).doesNotContain("train-set-3");

        List<String> sent = jdbc.sql("select payload from outbox_message where exchange = :e and payload like :r")
                .param("e", BusProperties.ML_EXCHANGE).param("r", "%" + id + "%").query(String.class).list();
        assertThat(sent).hasSize(1);
        validator.requireValid(Contract.BUS_ENVELOPE, sent.getFirst());
        String payload = json.readTree(sent.getFirst()).get("payload").toString();
        validator.requireValid(Contract.UNLEARN_REQUEST, payload);
        assertThat(payload).contains("train-set-3:ml-plan").contains(MODEL);
    }

    @Test
    void storesDeletedAndModelUnlearnedWithPassingChecksIsVerified() {
        UUID id = requestWithModel("ml-ok");

        service.onResult(storeDeleted(id, "s0"));
        assertThat(status(id)).isEqualTo(RequestStatus.FANNED_OUT); // still waiting for the model

        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.UNLEARNED, 1, true));
        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
        assertThat(branch(id)).isEqualTo(ModelBranch.REPORTED);
        assertThat(lineage.reachable("ml-ok")).isEmpty();
    }

    @Test
    void unlearnedButACheckFailedIsNotProofUnderTheStrictPolicy() {
        UUID id = requestWithModel("ml-leaky");

        service.onResult(storeDeleted(id, "s0"));
        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.UNLEARNED, 1, false));

        assertThat(status(id)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(branch(id)).isEqualTo(ModelBranch.NOT_COVERED);
        assertThat(modelTask(id).note()).contains("not proof").contains("membership-inference");
        assertThat(repo.events(id).getLast().reason()).contains("model " + MODEL);
        // Not VERIFIED, so the lineage graph is kept: the admin can retry once the model is fixed.
        assertThat(lineage.reachable("ml-leaky")).isNotEmpty();
        assertThat(service.retry(id)).containsExactly(DeletionService.MODEL_PREFIX + MODEL);
    }

    @Test
    void failedUnlearningIsRetriedWithANewAttemptAndStaleFailuresAreIgnored() {
        UUID id = requestWithModel("ml-retry");
        service.onResult(storeDeleted(id, "s0"));

        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.FAILED, 1, false));
        assertThat(modelTask(id).state()).isEqualTo(StoreTask.State.PENDING);
        assertThat(modelTask(id).note()).contains("unlearning failed on attempt 1");

        clock.advance(Duration.ofMinutes(2));
        service.retryDue();
        assertThat(modelTask(id).attempts()).isEqualTo(2);
        assertThat(jdbc.sql("select count(*) from outbox_message where exchange = :e and payload like :r")
                .param("e", BusProperties.ML_EXCHANGE).param("r", "%" + id + "%").query(Integer.class).single())
                .isEqualTo(2);

        String noteBefore = modelTask(id).note();
        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.FAILED, 1, false)); // late copy of attempt 1
        assertThat(modelTask(id).note()).isEqualTo(noteBefore);

        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.UNLEARNED, 2, true));
        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
    }

    @Test
    void aSilentModelIsGivenHoursNotSecondsBeforeTheRequestIsSentAgain() {
        UUID id = requestWithModel("ml-slow");
        service.onResult(storeDeleted(id, "s0"));

        clock.advance(Duration.ofHours(11));
        service.retryDue();
        assertThat(modelTask(id).attempts()).isEqualTo(1); // a store would have been retried long ago

        clock.advance(Duration.ofHours(2));
        service.retryDue();
        assertThat(modelTask(id).attempts()).isEqualTo(2);
        assertThat(modelTask(id).nextAttemptAt()).isAfter(clock.instant().plus(Duration.ofHours(11)));
        assertThat(status(id)).isEqualTo(RequestStatus.FANNED_OUT);
    }

    @Test
    void unlearnResultForAModelThatWasNeverAskedIsRejected() {
        UUID id = requestWithModel("ml-wrong");

        assertThatThrownBy(() -> service.onResult(unlearned(id, "model-other", UnlearnResult.Outcome.UNLEARNED, 1, true)))
                .isInstanceOf(RejectedMessageException.class)
                .hasMessageContaining("never asked model 'model-other'");
        assertThatThrownBy(() -> service.onResult(unlearned(UUID.randomUUID(), MODEL, UnlearnResult.Outcome.UNLEARNED, 1, true)))
                .isInstanceOf(RejectedMessageException.class)
                .hasMessageContaining("unknown request");
    }

    @Test
    void unlearnedWithoutAnyCheckIsNotProof() {
        UUID id = requestWithModel("ml-nocheck");
        service.onResult(storeDeleted(id, "s0"));
        UnlearnResult bare = new UnlearnResult(id, MODEL, UnlearnResult.Outcome.NOT_TRAINED, null, null, List.of(), null, null, null);
        service.onResult(json.writeValueAsString(new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                id + ":bare", id, BusEnvelope.Type.UNLEARN_RESULT, 1, clock.instant(), bare)));

        assertThat(status(id)).isEqualTo(RequestStatus.PARTIALLY_DONE);
        assertThat(modelTask(id).note()).contains("no forgetting check");
    }

    @Test
    void oldModelSuccessCannotReplaceTheCurrentAttempt() {
        UUID id = requestWithModel("ml-stale-success");
        service.onResult(storeDeleted(id, "s0"));
        clock.advance(Duration.ofHours(13));
        service.retryDue();
        assertThat(modelTask(id).attempts()).isEqualTo(2);
        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.UNLEARNED, 1, true));
        assertThat(status(id)).isEqualTo(RequestStatus.FANNED_OUT);
        service.onResult(unlearned(id, MODEL, UnlearnResult.Outcome.UNLEARNED, 2, true));
        assertThat(status(id)).isEqualTo(RequestStatus.VERIFIED);
    }
}
