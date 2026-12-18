package org.verifiabledeletion.api.request;

import java.util.UUID;

public class RequestNotFoundException extends RuntimeException {

    public RequestNotFoundException(UUID id) {
        super("No deletion request " + id);
    }
}
