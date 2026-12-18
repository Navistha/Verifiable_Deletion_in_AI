package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.List;
import java.util.UUID;

/** Contract 4: what a store handler reports back after deleting and scanning. */
@JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
public record StoreHandlerResult(
        UUID requestId,
        String store,
        Outcome outcome,
        boolean cleanupForced,
        Scan scan,
        String evidenceRef,
        String error) {

    public enum Outcome { DELETED, RETAINED_SHARED, NOT_FOUND, FAILED }

    public enum ScanMethod { CANARY, CONTENT_HASH, LOCATOR, NONE }

    @JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
    public record Scan(ScanMethod method, boolean clean, List<String> locationsFound) {
    }
}
