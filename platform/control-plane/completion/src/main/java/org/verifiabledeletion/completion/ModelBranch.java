package org.verifiabledeletion.completion;

/** Where the machine-unlearning side of a request stands. */
public enum ModelBranch {
    /** The subject's data never trained a model (true for the three audited apps). */
    NOT_APPLICABLE,
    /** We asked the ML worker and are waiting. */
    PENDING,
    /** The ML worker reported unlearning plus its checks. */
    REPORTED,
    /** The ML side was unavailable; store results still count, the verdict says so. */
    NOT_COVERED
}
