package org.verifiabledeletion.api.request;

/**
 * A bus message that can never be processed, however often we retry it: broken contract,
 * unknown request, a store we never asked. The listener sends it straight to the dead-letter
 * queue with the reason attached, instead of wasting retries on it.
 */
public class RejectedMessageException extends RuntimeException {

    public RejectedMessageException(String message) {
        super(message);
    }
}
