package org.verifiabledeletion.api.request;

import org.verifiabledeletion.contracts.RequestStatus;

import java.time.Instant;

/** One row of the request_event table: a state change (contract 2). */
public record RequestEventRecord(RequestStatus fromStatus, RequestStatus toStatus, String reason, Instant at) {
}
