package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.List;
import java.util.UUID;

/** Contract 7a (PROPOSAL, ml3 owns it): what the ML worker reports after unlearning and checking. */
@JsonInclude(JsonInclude.Include.NON_NULL)
public record UnlearnResult(UUID requestId, String model, Outcome outcome, String method, Boolean escalated,
                            List<Check> checks, Cost cost, String evidenceRef, String error) {

    public enum Outcome { UNLEARNED, NOT_TRAINED, FAILED }

    /** What the unlearning cost; recorded for the ladder study, never used to decide anything. */
    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record Cost(Double wallSeconds, Double gpuSeconds) {
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record Check(String name, boolean passed, Double value, Double threshold) {
    }
}
