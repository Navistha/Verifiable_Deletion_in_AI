package org.verifiabledeletion.contracts;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** Edge cases the example files do not cover. */
class ContractValidatorTest {

    private final ContractValidator validator = new ContractValidator();

    @Test
    void requestIdThatIsNotAUuidIsRejected() {
        String event = """
                {"schemaVersion":"0.1","requestId":"not-a-uuid","from":"RECEIVED","to":"FANNED_OUT","at":"2026-11-27T10:00:00Z"}""";
        assertThat(validator.validate(Contract.REQUEST_STATUS_EVENT, event)).isNotEmpty();
    }

    @Test
    void dateThatIsNotADateIsRejected() {
        String request = """
                {"schemaVersion":"0.1","subjectId":"u-1","idempotencyKey":"key-12345678","deadline":"next tuesday"}""";
        assertThat(validator.validate(Contract.DELETION_REQUEST, request)).isNotEmpty();
    }

    @Test
    void textThatIsNotJsonIsAContractProblemNotACrash() {
        assertThat(validator.validate(Contract.DELETION_REQUEST, "{\"subjectId\": ")).singleElement()
                .asString().startsWith("not valid JSON");
        assertThat(validator.validate(Contract.DELETION_REQUEST, "")).containsExactly("empty message");
    }

    @Test
    void requireValidThrowsWithEveryProblemListed() {
        assertThatThrownBy(() -> validator.requireValid(Contract.DELETION_REQUEST, "{}"))
                .isInstanceOf(ContractViolationException.class)
                .satisfies(e -> assertThat(((ContractViolationException) e).problems()).hasSizeGreaterThanOrEqualTo(3));
    }
}
