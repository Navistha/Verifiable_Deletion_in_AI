package org.verifiabledeletion.api.request;

/** The request is well-formed JSON that matches the contract, but makes no sense (HTTP 400). */
public class InvalidRequestException extends RuntimeException {

    public InvalidRequestException(String message) {
        super(message);
    }
}
