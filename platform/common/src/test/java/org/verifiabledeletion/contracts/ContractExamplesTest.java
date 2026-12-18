package org.verifiabledeletion.contracts;

import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * The contract test the plan asks for: every schema has one valid and one invalid example,
 * and the validator must accept the first and reject the second. ml3 runs the same examples
 * on the Python side, so both languages agree on what a valid message is.
 */
class ContractExamplesTest {

    private final ContractValidator validator = new ContractValidator();

    @ParameterizedTest
    @EnumSource(Contract.class)
    void validExampleIsAccepted(Contract contract) throws IOException {
        String json = example(contract, "valid");
        assertThat(validator.validate(contract, json)).as(contract + " valid example").isEmpty();
    }

    @ParameterizedTest
    @EnumSource(Contract.class)
    void invalidExampleIsRejected(Contract contract) throws IOException {
        String json = example(contract, "invalid");
        assertThat(validator.validate(contract, json)).as(contract + " invalid example").isNotEmpty();
    }

    private static String example(Contract contract, String kind) throws IOException {
        String path = "contracts/examples/" + contract.fileStem() + "." + kind + ".json";
        try (InputStream in = ContractExamplesTest.class.getClassLoader().getResourceAsStream(path)) {
            assertThat(in).as("missing example " + path).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }
}
