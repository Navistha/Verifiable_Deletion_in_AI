package org.verifiabledeletion.completion;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.UnlearnResult;
import org.verifiabledeletion.contracts.UnlearnResult.Check;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.PARTIALLY_DONE;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.VERIFIED;
import static org.verifiabledeletion.completion.CompletionDecision.Verdict.WAITING;

class UnlearningRuleTest {

    private static final UUID ID = UUID.randomUUID();
    private static final CompletionRule RULE = new CompletionRule();

    private static final StoreTask PROVEN_STORE = new StoreTask("postgres", StoreTask.State.REPORTED,
            new StoreHandlerResult(ID, "postgres", StoreHandlerResult.Outcome.DELETED, true,
                    new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.CONTENT_HASH, true, List.of()), "e", null));

    private static ModelTask model(UnlearnResult.Outcome outcome, List<Check> checks) {
        return new ModelTask("model-tier1", StoreTask.State.REPORTED,
                new UnlearnResult(ID, "model-tier1", outcome, "GRADIENT_ASCENT", false, checks, null, "ml:1", null));
    }

    @Test
    void unlearnedWithPassedChecksIsProof() {
        CompletionDecision d = RULE.evaluate(List.of(PROVEN_STORE),
                List.of(model(UnlearnResult.Outcome.UNLEARNED, List.of(new Check("mia", true, 0.5, 0.55)))), UnlearningPolicy.STRICT);
        assertThat(d.verdict()).isEqualTo(VERIFIED);
        assertThat(d.reasons()).anyMatch(r -> r.contains("model-tier1: UNLEARNED by GRADIENT_ASCENT, checks passed"));
    }

    @Test
    void noChecksOrAFailedCheckIsNotProof() {
        assertThat(CompletionRule.problemWithUnlearning(
                new UnlearnResult(ID, "m", UnlearnResult.Outcome.UNLEARNED, null, null, List.of(), null, null, null)))
                .contains("no forgetting check");
        assertThat(CompletionRule.problemWithUnlearning(
                new UnlearnResult(ID, "m", UnlearnResult.Outcome.NOT_TRAINED, null, null,
                        List.of(new Check("mia", true, null, null), new Check("canary", false, null, null)), null, null, null)))
                .contains("checks failed: canary");
    }

    @Test
    void strictPolicyBlocksVerifiedWhenUnlearningIsNotProven() {
        CompletionDecision d = RULE.evaluate(List.of(PROVEN_STORE),
                List.of(model(UnlearnResult.Outcome.FAILED, List.of())), UnlearningPolicy.STRICT);
        assertThat(d.verdict()).isEqualTo(PARTIALLY_DONE);
        assertThat(d.reasons()).singleElement().asString().contains("unlearning failed");
    }

    @Test
    void storesOnlyPolicyVerifiesButSaysTheModelIsNotCovered() {
        CompletionDecision d = RULE.evaluate(List.of(PROVEN_STORE),
                List.of(model(UnlearnResult.Outcome.FAILED, List.of())), UnlearningPolicy.STORES_ONLY);
        assertThat(d.verdict()).isEqualTo(VERIFIED);
        assertThat(d.reasons()).anyMatch(r -> r.contains("not covered"))
                .anyMatch(r -> r.contains("policy STORES_ONLY: not blocking"));
    }

    @Test
    void pendingModelKeepsTheRequestWaiting() {
        CompletionDecision d = RULE.evaluate(List.of(PROVEN_STORE),
                List.of(new ModelTask("model-tier1", StoreTask.State.PENDING, null)), UnlearningPolicy.STRICT);
        assertThat(d.verdict()).isEqualTo(WAITING);
    }

    @Test
    void noModelsBehavesExactlyAsBefore() {
        assertThat(RULE.evaluate(List.of(PROVEN_STORE), List.of(), UnlearningPolicy.STRICT))
                .isEqualTo(RULE.evaluate(List.of(PROVEN_STORE), ModelBranch.NOT_APPLICABLE));
    }
}
