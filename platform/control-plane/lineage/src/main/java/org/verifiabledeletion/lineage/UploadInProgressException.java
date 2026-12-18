package org.verifiabledeletion.lineage;

public class UploadInProgressException extends RuntimeException {
    public UploadInProgressException() {
        super("A related upload or deletion is in progress. Retry after it completes.");
    }
}
