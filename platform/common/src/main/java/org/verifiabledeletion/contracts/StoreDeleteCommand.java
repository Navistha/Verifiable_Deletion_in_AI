package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.List;
import java.util.UUID;

/**
 * Contract 3a: what one store handler must delete. Built from the lineage graph.
 *
 * A Java "record" is a class whose only job is to carry data: the compiler writes the
 * constructor, the getters (requestId(), store(), ...), equals, hashCode and toString.
 */
@JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
public record StoreDeleteCommand(UUID requestId, String store, List<Target> targets, boolean forceCleanup) {

    @JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
    public record Target(String kind, String locator, String contentHash) {
    }
}
