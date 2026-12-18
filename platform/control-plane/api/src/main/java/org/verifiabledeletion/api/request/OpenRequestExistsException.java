package org.verifiabledeletion.api.request;

import java.util.UUID;

/** A second request for a subject that already has one in progress (HTTP 409). */
public class OpenRequestExistsException extends RuntimeException {

    private final UUID existingRequestId;

    public OpenRequestExistsException(String subjectId, UUID existingRequestId) {
        super("Subject " + subjectId + " already has deletion request " + existingRequestId + " in progress");
        this.existingRequestId = existingRequestId;
    }

    public UUID existingRequestId() {
        return existingRequestId;
    }
}
