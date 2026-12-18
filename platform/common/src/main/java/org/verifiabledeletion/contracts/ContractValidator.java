package org.verifiabledeletion.contracts;

import com.networknt.schema.Error;
import com.networknt.schema.InputFormat;
import com.networknt.schema.Schema;
import com.networknt.schema.SchemaRegistry;
import com.networknt.schema.SchemaRegistryConfig;
import com.networknt.schema.SpecificationVersion;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;

/**
 * Checks a JSON message against its contract before we trust it.
 *
 * Rule from the plan: "a message that fails schema validation is rejected and logged".
 * The API and the bus both call {@link #requireValid} on everything that comes in.
 *
 * Thread safety: the schemas are loaded once in the constructor and never changed,
 * so one instance can be shared by every thread (Spring creates exactly one).
 */
public final class ContractValidator {

    private final Map<Contract, Schema> schemas = new EnumMap<>(Contract.class);

    public ContractValidator() {
        // In JSON Schema 2020-12, "format" (uuid, date-time) is only a hint unless you switch
        // assertions on. We switch them on: a request id that is not a UUID must be rejected here,
        // not crash later when Java tries to parse it.
        SchemaRegistryConfig config = SchemaRegistryConfig.builder().formatAssertionsEnabled(true).build();
        SchemaRegistry registry = SchemaRegistry.withDefaultDialect(SpecificationVersion.DRAFT_2020_12,
                builder -> builder.schemaRegistryConfig(config));
        for (Contract contract : Contract.values()) {
            try (InputStream in = ContractValidator.class.getClassLoader()
                    .getResourceAsStream(contract.schemaResource())) {
                if (in == null) {
                    throw new IllegalStateException("Schema not on classpath: " + contract.schemaResource());
                }
                schemas.put(contract, registry.getSchema(in));
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        }
    }

    /** Returns every problem found; an empty list means the message is valid. */
    public List<String> validate(Contract contract, String json) {
        if (json == null || json.isBlank()) {
            return List.of("empty message");
        }
        List<Error> errors;
        try {
            errors = schemas.get(contract).validate(json, InputFormat.JSON);
        } catch (RuntimeException notJson) {
            // The text is not JSON at all (for example a missing brace). That is a broken
            // message, not a server error, so report it like any other contract problem.
            return List.of("not valid JSON: " + notJson.getMessage());
        }
        return errors.stream().map(Error::toString).toList();
    }

    /** Throws {@link ContractViolationException} if the message breaks its contract. */
    public void requireValid(Contract contract, String json) {
        List<String> problems = validate(contract, json);
        if (!problems.isEmpty()) {
            throw new ContractViolationException(contract, problems);
        }
    }
}
