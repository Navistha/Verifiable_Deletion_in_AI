package org.verifiabledeletion.completion;

/**
 * What a failed or unproven unlearning does to the request. A TEAM decision (ml3 owns the
 * unlearning side); the control plane supports both and defaults to STRICT.
 */
public enum UnlearningPolicy {
    /** Unlearning without proof blocks VERIFIED, like a store without proof: PARTIALLY_DONE. */
    STRICT,
    /**
     * Stores alone can make the request VERIFIED; the model is marked NOT_COVERED and the reason
     * says so. Matches the plan's "ML side unavailable: store results still count, the verdict says so".
     */
    STORES_ONLY
}
