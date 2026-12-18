package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** Contract 7 (PROPOSAL, ml3 owns it): ask the ML worker to make one model forget some training examples. */
@JsonInclude(JsonInclude.Include.NON_NULL)
public record UnlearnRequest(UUID requestId, String model, List<String> targets, Instant deadline) {
}
