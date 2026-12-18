package org.verifiabledeletion.api.request;

/** An admin action that does not fit the request's current state (HTTP 409). */
public class IllegalActionException extends RuntimeException {

    public IllegalActionException(String message) {
        super(message);
    }
}
