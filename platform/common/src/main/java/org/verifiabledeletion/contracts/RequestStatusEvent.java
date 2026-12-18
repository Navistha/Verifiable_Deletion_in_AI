package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.time.Instant;
import java.util.UUID;

/** Contract 2: published on exchange vd.events every time a request changes state. */
@JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
public record RequestStatusEvent(String schemaVersion, UUID requestId, RequestStatus from, RequestStatus to,
                                 Instant at, String reason) {
}
