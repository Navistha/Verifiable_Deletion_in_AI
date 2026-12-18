package org.verifiabledeletion.contracts;

/** The states a deletion request can be in (contract 2). Allowed moves live in the api module. */
public enum RequestStatus {
    RECEIVED,
    FANNED_OUT,
    PARTIALLY_DONE,
    VERIFIED,
    FAILED,
    EXPIRED
}
