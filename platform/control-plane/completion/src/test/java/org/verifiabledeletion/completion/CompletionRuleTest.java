package org.verifiabledeletion.completion;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.StoreHandlerResult.Outcome;
import org.verifiabledeletion.contracts.StoreHandlerResult.Scan;
import org.verifiabledeletion.contracts.StoreHandlerResult.ScanMethod;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.PARTIALLY_DONE;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.VERIFIED;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.WAITING;

class CompletionRuleTest {

    private static final UUID REQ = UUID.randomUUID();
    private final CompletionRule rule = new CompletionRule();

    private static StoreTask reported(String store, Outcome outcome, boolean cleanup, ScanMethod method, boolean clean) {
        var result = new StoreHandlerResult(REQ, store, outcome, cleanup, new Scan(method, clean, List.of()), null, null);
        return new StoreTask(store, StoreTask.State.REPORTED, result);
    }

    @Test
    void allStoresProvenMeansVerified() {
        var tasks = List.of(
                reported("postgres", Outcome.DELETED, true, ScanMethod.CONTENT_HASH, true),
                reported("redis", Outcome.NOT_FOUND, false, ScanMethod.LOCATOR, true),
                reported("pgvector", Outcome.DELETED, true, ScanMethod.CONTENT_HASH, true));
        assertThat(rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(VERIFIED);
    }

    @Test
    void oneStoreStillPendingMeansWaiting() {
        var tasks = List.of(
                reported("postgres", Outcome.DELETED, true, ScanMethod.CONTENT_HASH, true),
                new StoreTask("redis", StoreTask.State.PENDING, null));
        assertThat(rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(WAITING);
    }

    @Test
    void deleteWithoutForcedCleanupIsNotProof() {
        var tasks = List.of(reported("postgres", Outcome.DELETED, false, ScanMethod.CONTENT_HASH, true));
        var decision = rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE);
        assertThat(decision.verdict()).isEqualTo(PARTIALLY_DONE);
        assertThat(decision.reasons()).singleElement().asString().contains("cleanup was not forced");
    }

    @Test
    void deleteThatWasNeverScannedIsNotProof() {
        var tasks = List.of(reported("minio", Outcome.DELETED, true, ScanMethod.NONE, true));
        assertThat(rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(PARTIALLY_DONE);
    }

    @Test
    void dirtyScanIsNotProof() {
        var tasks = List.of(reported("postgres", Outcome.DELETED, true, ScanMethod.CANARY, false));
        assertThat(rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(PARTIALLY_DONE);
    }

    @Test
    void storeThatGaveUpMeansPartiallyDone() {
        var tasks = List.of(new StoreTask("mysql", StoreTask.State.GAVE_UP, null));
        assertThat(rule.evaluate(tasks, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(PARTIALLY_DONE);
    }

    @Test
    void pendingModelBranchKeepsUsWaiting() {
        var tasks = List.of(reported("postgres", Outcome.DELETED, true, ScanMethod.CONTENT_HASH, true));
        assertThat(rule.evaluate(tasks, ModelBranch.PENDING).verdict()).isEqualTo(WAITING);
    }

    @Test
    void modelNotCoveredStillVerifiesStoresButSaysSo() {
        var tasks = List.of(reported("postgres", Outcome.DELETED, true, ScanMethod.CONTENT_HASH, true));
        var decision = rule.evaluate(tasks, ModelBranch.NOT_COVERED);
        assertThat(decision.verdict()).isEqualTo(VERIFIED);
        assertThat(decision.reasons()).anyMatch(r -> r.contains("not covered"));
    }

    @Test
    void aCleanFlagCannotOverrideRemainingLocations() {
        for (Outcome outcome : List.of(Outcome.DELETED, Outcome.NOT_FOUND)) {
            var scan = new Scan(ScanMethod.LOCATOR, true, List.of("row-7"));
            var result = new StoreHandlerResult(REQ, "redis", outcome, true, scan, null, null);
            assertThat(CompletionRule.problemWith(result)).contains("remaining locations");
        }
    }

    @Test
    void missingMethodAndWrongStoreCannotProveDeletion() {
        var result = new StoreHandlerResult(REQ, "redis", Outcome.DELETED, true,
                new Scan(null, true, null), null, null);
        assertThat(CompletionRule.problemWith(result)).isNotNull();
        var proof = reported("redis", Outcome.DELETED, true, ScanMethod.LOCATOR, true);
        var other = new StoreTask("postgres", StoreTask.State.REPORTED, proof.lastResult());
        assertThat(rule.evaluate(List.of(other), ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(PARTIALLY_DONE);
    }
}
